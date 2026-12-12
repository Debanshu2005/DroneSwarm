import asyncio
import socket
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock

import pytest

from DroneOS.perception.aggregator import GeoreferencedDetection, TrackAggregator
from DroneOS.shared.communication.network_node import UdpNetworkAdapter
from DroneOS.shared.communication.serializers import JsonSerializer
from DroneOS.shared.protocol.messages import MessageType
from gfs.config import GFSConfig
from gfs.database import init_db
from gfs.service import GFSService
from relay.relay import UdpWebsocketRelay


@pytest.mark.parametrize("secret", [None, "super-secret-hmac-key"])
def test_signed_clear_real_udp_roundtrip(tmp_path: Path, monkeypatch, secret):
    if secret is not None:
        monkeypatch.setenv("DRONE_NET_SECRET", secret)
    else:
        monkeypatch.delenv("DRONE_NET_SECRET", raising=False)

    db_path = tmp_path / "gfs.db"
    init_db(str(db_path))

    # Pick free ephemeral UDP ports for drone receiver and GFS inbox
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s1, socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s2:
        s1.bind(("127.0.0.1", 0))
        drone_port = s1.getsockname()[1]
        s2.bind(("127.0.0.1", 0))
        gfs_port = s2.getsockname()[1]

    agg = TrackAggregator(
        drone_id="drone1",
        min_hits=1,
        min_temporal_separation_s=0.0,
        min_drone_displacement_m=0.0,
        gps_sigma_m=0.0,
        session_generation=1,
    )
    det = GeoreferencedDetection(label="rubbish", confidence=0.88, lat=47.64, lon=-122.14)
    emitted = agg.update([det], now=100.0)
    assert len(emitted) == 1
    assert len(agg.tracks) == 1

    received_clear = False

    async def _run():
        serializer = JsonSerializer()
        drone_net = UdpNetworkAdapter(
            node_id="drone1",
            host="127.0.0.1",
            port=drone_port,
            broadcast_address="127.0.0.1",
            serializer=serializer,
        )

        async def on_msg(msg):
            nonlocal received_clear
            if msg.msg_type == MessageType.PERCEPTION_CLEAR:
                agg.clear()
                received_clear = True

        drone_net.callbacks.append(on_msg)
        await drone_net.start()

        # Real UDP socket for relay transport
        loop = asyncio.get_running_loop()
        relay_transport, _ = await loop.create_datagram_endpoint(
            asyncio.DatagramProtocol,
            local_addr=("127.0.0.1", 0),
        )

        relay = UdpWebsocketRelay(
            ws_port=0,
            udp_bind_port=0,
            udp_target_host="127.0.0.1",
            udp_target_port=drone_port,
            udp_broadcast_addr="127.0.0.1",
            gfs_db_path=str(db_path),
            relay_ack_db=str(tmp_path / "relay_acks.db"),
        )
        relay.transport = relay_transport

        # Also bind GFS inbox on ephemeral port to verify GFS accepts gfs_clear
        gfs_sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        gfs_sock.bind(("127.0.0.1", gfs_port))
        gfs_sock.setblocking(False)
        gfs_svc = GFSService(GFSConfig(db_path=str(db_path), inbox_udp_port=gfs_port, outbox_udp_port=0))

        ws = MagicMock()
        ws.send = AsyncMock()
        relay.clients = {ws}

        try:
            await relay._handle_gfs_clear_request(ws, {"type": "gfs_clear_request"})
            # Wait briefly for UDP delivery to drone_net
            for _ in range(30):
                if received_clear:
                    break
                await asyncio.sleep(0.02)

            # Verify GFS inbox verification on the exact gfs_clear payload built by relay
            from DroneOS.shared.protocol.messages import GfsClearMessage
            gfs_pkt = relay._sign_message_dict(
                GfsClearMessage(sender_id="relay", timestamp=1234.5).model_dump(mode="json", exclude={"hmac_sig"})
            )
            assert gfs_svc._verify_incoming_packet(gfs_pkt, ("127.0.0.1", 12345)) is True
        finally:
            relay_transport.close()
            gfs_sock.close()
            await drone_net.stop()

    asyncio.run(_run())
    assert received_clear is True, f"Drone receiver failed to verify perception_clear (secret={bool(secret)})"
    assert len(agg.tracks) == 0, "Aggregator tracks were not cleared after perception_clear"
