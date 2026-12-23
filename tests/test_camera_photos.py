import asyncio
import base64
import json
import socket
import time
from unittest.mock import AsyncMock

import cv2
import numpy as np
import pytest
import websockets

from DroneOS.perception.pipeline import PerceptionPipeline
from DroneOS.perception.types import Detection, Frame
from DroneOS.shared.communication.network_node import UdpNetworkAdapter
from DroneOS.shared.communication.serializers import JsonSerializer
from DroneOS.shared.config.models import PerceptionConfig
from DroneOS.tests.test_perception_pipeline import FakeDetector, FakeFrameSource, make_valid_telemetry
from gfs.config import GFSConfig
from gfs.service import GFSService
from relay.relay import UdpWebsocketRelay


def free_port(kind):
    with socket.socket(socket.AF_INET, kind) as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


async def receive_type(ws, kind):
    async with asyncio.timeout(5):
        while True:
            msg = json.loads(await ws.recv())
            if (msg.get("msg_type") or msg.get("type")) == kind:
                return msg


def image_from_reply(reply):
    assert reply["status"] == "ok"
    return cv2.imdecode(np.frombuffer(base64.b64decode(reply["jpeg"]), dtype=np.uint8), cv2.IMREAD_COLOR)


@pytest.mark.asyncio
async def test_detection_photo_and_disarmed_preview_over_real_relay(tmp_path, monkeypatch):
    monkeypatch.setenv("DRONEOS_CAMERA_DIR", str(tmp_path / "photos"))
    monkeypatch.setenv("RELAY_AUTH_TOKEN", "test-camera-token")
    monkeypatch.setenv("DRONE_NET_SECRET", "test-drone-secret")
    ws_port = free_port(socket.SOCK_STREAM)
    relay_udp, inbox, ack, drone_port = [free_port(socket.SOCK_DGRAM) for _ in range(4)]
    gfs = GFSService(GFSConfig(db_path=str(tmp_path / "gfs.db"), inbox_udp_port=inbox,
                               ack_udp_port=ack, outbox_targets=[f"127.0.0.1:{relay_udp}"]))
    gfs._ensure_sockets()
    relay = UdpWebsocketRelay(ws_host="127.0.0.1", ws_port=ws_port, udp_bind_port=relay_udp,
                              udp_target_host="127.0.0.1", udp_target_port=drone_port,
                              gfs_db_path=gfs.config.db_path, relay_ack_db=str(tmp_path / "ack.db"))
    network = UdpNetworkAdapter("drone1", "127.0.0.1", drone_port, "127.0.0.1", JsonSerializer(),
                                peer_endpoints=[("127.0.0.1", relay_udp)])
    await network.start()

    captured = time.time() - 1.2
    original = np.full((240, 320, 3), (180, 40, 24), dtype=np.uint8)
    source = FakeFrameSource(Frame(original, captured), is_synthetic=False)
    detector = FakeDetector([Detection((130, 100, 170, 128), 0.91, "rubbish")])
    flight = AsyncMock()
    flight.get_telemetry.return_value = make_valid_telemetry()
    flight.get_telemetry.return_value.timestamp = captured
    pipeline = PerceptionPipeline("drone1", source, detector, flight, network,
                                  PerceptionConfig(camera_photos=True, min_hits=1, decoupled_capture=False,
                                                   gfs_host="127.0.0.1", gfs_port=inbox),
                                  session_id="camera-test", session_generation=1)
    relay_task = asyncio.create_task(relay.start())
    try:
        async with asyncio.timeout(5):
            while relay.transport is None:
                await asyncio.sleep(0.02)
            while True:
                try:
                    ws = await websockets.connect(f"ws://127.0.0.1:{ws_port}")
                    break
                except OSError:
                    await asyncio.sleep(0.02)
        async with ws:
            await ws.send(json.dumps({"type": "AUTH", "token": "test-camera-token"}))
            assert (await receive_type(ws, "AUTH_ACK"))["status"] == "ok"
            await pipeline._step()
            local = await receive_type(ws, "detection")
            track_id = local["detections"][0]["id"]
            gfs.poll_once()
            fused = await receive_type(ws, "detection")
            assert fused["detections"][0]["camera_refs"] == {"drone1": track_id}
            await ws.send(json.dumps({"type": "gfs_snapshot_request", "request_id": "snapshot"}))
            snapshot = await receive_type(ws, "gfs_snapshot_response")
            assert snapshot["objects"][0]["camera_refs"] == {"drone1": track_id}

            # Refresh sees a different frame. The stored evidence must still be the original input.
            source.frame = Frame(np.full_like(original, (25, 125, 200)), time.time())
            flight.get_telemetry.return_value.armed_state = "DISARMED"
            await pipeline.start()
            await pipeline._photo_task
            async with asyncio.timeout(5):
                while not pipeline.camera_photos.presence.exists():
                    await asyncio.sleep(0.02)

            request = {"type": "camera_photo_request", "drone_id": "drone1", "track_id": track_id}
            await ws.send(json.dumps({**request, "request_id": "evidence"}))
            photo = await receive_type(ws, "camera_photo_response")
            assert photo["request_id"] == "evidence"
            assert photo["captured_at_ms"] == round(captured * 1000)
            image = image_from_reply(photo)
            assert np.allclose(image[30, 30], (180, 40, 24), atol=6)
            assert image[100, 150, 1] > 120  # Bounding box retained at the original coordinates.

            await ws.send(json.dumps({**request, "request_id": "preview", "track_id": None}))
            preview = await receive_type(ws, "camera_photo_response")
            assert preview["request_id"] == "preview"
            assert np.allclose(image_from_reply(preview)[30, 30], (25, 125, 200), atol=6)

            for index, color in enumerate(((123, 50, 20), (54, 175, 23))):
                await asyncio.sleep(0.42)
                source.frame = Frame(np.full((720, 1280, 3), color, dtype=np.uint8), time.time())
                await ws.send(json.dumps({**request, "request_id": f"preview-{index}", "track_id": None}))
                preview = await receive_type(ws, "camera_photo_response")
                assert preview["request_id"] == f"preview-{index}"
                image = image_from_reply(preview)
                assert image.shape == (270, 480, 3)
                assert np.allclose(image[30, 30], color, atol=6)

            await ws.send(json.dumps({**request, "request_id": "pending", "track_id": "missing-track"}))
            await ws.send(json.dumps({"type": "camera_photo_cancel", "request_id": "pending"}))
            await ws.send(json.dumps({**request, "request_id": "after-cancel"}))
            assert (await receive_type(ws, "camera_photo_response"))["request_id"] == "after-cancel"

            await ws.send(json.dumps({**request, "request_id": "invalid", "track_id": "../preview"}))
            invalid = await receive_type(ws, "camera_photo_response")
            assert invalid["request_id"] == "invalid" and invalid["status"] == "unavailable"
            assert "jpeg" not in invalid
    finally:
        await pipeline.stop()
        await network.stop()
        relay_task.cancel()
        await asyncio.gather(relay_task, return_exceptions=True)
        if relay.transport:
            relay.transport.close()
        gfs.close_sockets()
