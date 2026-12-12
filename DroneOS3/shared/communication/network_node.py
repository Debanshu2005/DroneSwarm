import asyncio
import hashlib
import hmac
import json
import os
import socket
from pydantic import ValidationError
from typing import Callable, Coroutine, Any, List, Optional

from DroneOS3.shared.communication.interfaces import INetworkAdapter, IMessageSerializer
from DroneOS3.shared.protocol.messages import BaseMessage
from DroneOS3.shared.utils.logger import setup_logger

logger = setup_logger("UdpNetworkNode")

class UdpNetworkAdapter(INetworkAdapter):
    """
    A basic UDP Network Adapter for local LAN communication and discovery.
    Uses a simple broadcast for all messages for now to satisfy LAN auto-discovery.
    In a more advanced implementation, this could use TCP for reliable messages and UDP for telemetry.
    """
    def __init__(self, node_id: str, host: str, port: int, broadcast_address: str, 
                 serializer: IMessageSerializer, peer_host: Optional[str] = None, peer_port: Optional[int] = None,
                 peer_endpoints: Optional[List[tuple[str, int]]] = None):
        self.node_id = node_id
        self.host = host
        self.port = port
        self.broadcast_address = broadcast_address
        self.serializer = serializer
        self.configured_peer_host = peer_host
        self.configured_peer_port = peer_port
        self.configured_peer_endpoints = peer_endpoints or []
        self.trace_network = os.getenv("DRONEOS_DIAGNOSTIC_TRACE", "").lower() in {"1", "true", "yes", "on"}
        self.net_secret = os.getenv("DRONE_NET_SECRET")
        self.known_endpoints = {}
        self.callbacks: List[Callable[[BaseMessage], Coroutine[Any, Any, None]]] = []
        
        self.transport = None
        self.protocol = None
        self._running = False
        self._active_tasks = set()
        self.loop = None

    def _signature_payload(self, message: BaseMessage) -> bytes:
        payload = message.model_dump(mode="json", exclude={"hmac_sig"})
        return json.dumps(payload, sort_keys=True, separators=(",", ":")).encode("utf-8")

    def _sign_message(self, message: BaseMessage) -> BaseMessage:
        if not self.net_secret:
            return message
        digest = hmac.new(
            self.net_secret.encode("utf-8"),
            self._signature_payload(message),
            hashlib.sha256
        ).hexdigest()
        return message.model_copy(update={"hmac_sig": digest})

    def _verify_message_signature(self, message: BaseMessage, addr: tuple) -> bool:
        if not self.net_secret:
            return True
        received_sig = getattr(message, "hmac_sig", None)
        if not received_sig:
            logger.warning(f"Packet rejected: Missing HMAC signature from {addr}")
            return False
        expected_sig = hmac.new(
            self.net_secret.encode("utf-8"),
            self._signature_payload(message),
            hashlib.sha256
        ).hexdigest()
        if not hmac.compare_digest(received_sig, expected_sig):
            logger.warning(f"Packet rejected: Invalid HMAC signature from {addr}")
            return False
        return True
        
    class _UdpProtocol(asyncio.DatagramProtocol):
        def __init__(self, adapter: 'UdpNetworkAdapter'):
            self.adapter = adapter
            self.transport = None
            
        def connection_made(self, transport):
            self.transport = transport
            logger.info(f"UDP connection made on {self.adapter.port}")

        def datagram_received(self, data, addr):
            # Do not process our own broadcasts if they loop back
            logger.debug(f"Raw datagram received from {addr} ({len(data)} bytes)")
            if self.adapter.trace_network:
                logger.info(f"TRACE UDP_RX port={self.adapter.port} from={addr} bytes={len(data)} payload={data[:300]!r}")
            if self.adapter.loop and self.adapter.loop.is_running():
                task = self.adapter.loop.create_task(self.adapter._handle_incoming(data, addr))
                # Keep a strong reference to avoid silent GC drops in asyncio
                self.adapter._active_tasks.add(task)
                task.add_done_callback(self.adapter._active_tasks.discard)

    async def start(self) -> None:
        if self._running:
            return
            
        self.loop = asyncio.get_running_loop()
        
        # Create UDP socket
        sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_BROADCAST, 1)
        
        # Disable WSAECONNRESET on Windows to prevent asyncio DatagramProtocol from crashing
        # when sending to a disconnected UDP peer (ICMP Port Unreachable).
        if os.name == 'nt':
            try:
                import ctypes
                SIO_UDP_CONNRESET = 0x9800000C
                in_buffer = ctypes.c_uint32(0)
                bytes_returned = ctypes.c_uint32(0)
                ws2_32 = ctypes.windll.ws2_32
                result = ws2_32.WSAIoctl(
                    sock.fileno(),
                    SIO_UDP_CONNRESET,
                    ctypes.byref(in_buffer),
                    ctypes.sizeof(in_buffer),
                    None,
                    0,
                    ctypes.byref(bytes_returned),
                    None,
                    None
                )
                if result != 0:
                    logger.warning(f"WSAIoctl SIO_UDP_CONNRESET failed: {ws2_32.WSAGetLastError()}")
            except Exception as e:
                logger.warning(f"Could not disable SIO_UDP_CONNRESET: {e}")


        
        try:
            sock.bind((self.host, self.port))
        except OSError as e:
            logger.error(f"Failed to bind to {self.host}:{self.port} - {e}")
            raise
            
        self.transport, self.protocol = await self.loop.create_datagram_endpoint(
            lambda: self._UdpProtocol(self),
            sock=sock
        )
        self._running = True
        logger.info(f"UdpNetworkAdapter started on {self.host}:{self.port}")

    async def stop(self) -> None:
        if not self._running:
            return
        if self.transport:
            self.transport.close()
        self._running = False
        
        for task in self._active_tasks:
            if not task.done():
                task.cancel()
        self._active_tasks.clear()
        
        logger.info("UdpNetworkAdapter stopped.")

    async def send_message(self, target_id: str, message: BaseMessage) -> None:
        if not self.transport:
            return
            
        if target_id in self.known_endpoints:
            addr = self.known_endpoints[target_id]
            data = self.serializer.serialize(self._sign_message(message))
            self.transport.sendto(data, addr)
            logger.debug(f"Packet sent (Learned Unicast) to {target_id} at {addr[0]}:{addr[1]}")
        else:
            await self.broadcast_message(message)

    async def broadcast_message(self, message: BaseMessage) -> None:
        if not self.transport:
            logger.warning("Attempted to send message while adapter is stopped.")
            return
            
        try:
            data = self.serializer.serialize(self._sign_message(message))
            
            if self.configured_peer_endpoints:
                # Simulation uses unique loopback ports.  Send a copy to each
                # peer DroneOS node and to this node's relay deterministically.
                for addr in dict.fromkeys(self.configured_peer_endpoints):
                    self.transport.sendto(data, addr)
                    if self.trace_network:
                        logger.info(f"TRACE UDP_TX port={self.port} to={addr} type={message.msg_type.value} cmd_id={getattr(message, 'cmd_id', None)}")
                    logger.debug(f"Packet sent (Configured Endpoint) to {addr[0]}:{addr[1]}")
                return

            if self.configured_peer_host and self.configured_peer_port:
                addr = (self.configured_peer_host, self.configured_peer_port)
                self.transport.sendto(data, addr)
                logger.debug(f"Packet sent (Configured Unicast) to {addr[0]}:{addr[1]}")
                return

            # 1. Discovery broadcast on this adapter's own port
            discovery_addr = (self.broadcast_address, self.port)
            self.transport.sendto(data, discovery_addr)
            logger.debug(f"Packet sent (Discovery Broadcast) to {discovery_addr[0]}:{discovery_addr[1]}")

            # 2. Existing relay-forwarding broadcast
            if self.configured_peer_port:
                relay_addr = (self.broadcast_address, self.configured_peer_port)
                self.transport.sendto(data, relay_addr)
                logger.debug(f"Packet sent (Relay Forward) to {relay_addr[0]}:{relay_addr[1]}")
                
        except OSError as e:
            logger.exception(f"Failed to transmit message: {e}")

    async def send_to_address(self, host: str, port: int, message: BaseMessage) -> None:
        if not self.transport:
            logger.warning("Attempted to send message while adapter is stopped.")
            return
        try:
            data = self.serializer.serialize(self._sign_message(message))
            self.transport.sendto(data, (host, int(port)))
            logger.debug(f"Packet sent (Direct UDP) to {host}:{int(port)}")
        except OSError as e:
            logger.warning(f"Failed to transmit direct UDP message to {host}:{port}: {e}")

    def register_callback(self, callback: Callable[[BaseMessage], Coroutine[Any, Any, None]]) -> None:
        self.callbacks.append(callback)

    async def _handle_incoming(self, data: bytes, addr: tuple) -> None:
        if not data: return
        # MAVLink 1 is 0xFE, MAVLink 2 is 0xFD
        if data[0] in (0xFE, 0xFD):
            # Silently ignore binary MAVLink packets
            return
        # Basic check for JSON
        if data[0] not in (ord('{'), ord('[')):
            logger.warning(f"Packet rejected: Not a valid JSON payload from {addr}")
            return
            
        try:
            message = self.serializer.deserialize(data)
        except ValidationError as e:
            logger.warning(f"Packet rejected (Schema mismatch) from {addr}: {e}")
            return
        except Exception as e:
            logger.exception(f"Packet rejected: Error parsing datagram from {addr}: {e}")
            return

        logger.debug(f"Packet validated: sender={message.sender_id}, type={message.msg_type.value}")
        if self.trace_network:
            logger.info(f"TRACE MESSAGE_RX port={self.port} sender={message.sender_id} target={message.target_id} type={message.msg_type.value} cmd_id={getattr(message, 'cmd_id', None)}")

        if not self._verify_message_signature(message, addr):
            return
        
        # Ignore our own messages
        if message.sender_id == self.node_id:
            logger.debug(f"Packet rejected: Dropping loopback packet from self ({self.node_id})")
            return
            
        # Dynamic Unicast Peer Learning
        if message.sender_id not in self.known_endpoints:
            logger.debug(f"Peer learned: {message.sender_id} at {addr[0]}:{addr[1]}")
            if self.configured_peer_host is None:
                logger.info(f"Connection established! Learned peer endpoint: {addr[0]}:{addr[1]}")
        elif self.known_endpoints[message.sender_id] != addr:
            logger.debug(f"Peer updated: {message.sender_id} moved to {addr[0]}:{addr[1]}")
            
        self.known_endpoints[message.sender_id] = addr
            
        for callback in self.callbacks:
            try:
                await callback(message)
            except Exception as e:
                logger.exception(f"Internal Application Error during callback execution for {message.msg_type.value}: {e}")
