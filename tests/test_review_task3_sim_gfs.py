import asyncio
import json
import os
import socket
import subprocess
import sys
import time
from pathlib import Path
from unittest.mock import MagicMock, patch

import websockets

REPO_ROOT = Path(__file__).resolve().parents[1]


def _free_tcp_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def _free_udp_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def test_start_drone1_spawns_gfs_in_sim_mode(monkeypatch):
    import start_drone1

    monkeypatch.setenv("DRONEOS_PROFILE", "sim")
    monkeypatch.delenv("DRONEOS_EXTERNAL_RELAY", raising=False)
    monkeypatch.setattr("sys.argv", ["start_drone1.py"])

    fake_app = MagicMock()
    fake_proc = MagicMock()
    fake_proc.poll.return_value = None
    fake_proc.pid = 9999

    with patch("subprocess.Popen", return_value=fake_proc) as mock_popen, \
         patch("start_drone1.wait_for_relay_ready"), \
         patch("start_drone1._is_udp_port_in_use", return_value=False), \
         patch("asyncio.run"), \
         patch("DroneOS.main.DroneOSApp", return_value=fake_app):
        start_drone1.main()

    assert mock_popen.call_count == 2
    gfs_call = mock_popen.call_args_list[1]
    assert gfs_call.args[0][-2:] == ["-m", "gfs.service"]
    assert gfs_call.kwargs["env"]["GFS_OUTBOX_TARGETS"] == "127.0.0.1:14650"
    assert gfs_call.kwargs["env"]["GFS_DB_PATH"] == "data/gfs.db"


def test_start_drone1_skips_gfs_when_inbox_port_in_use(monkeypatch):
    import start_drone1

    monkeypatch.setenv("DRONEOS_PROFILE", "sim")
    monkeypatch.delenv("DRONEOS_EXTERNAL_RELAY", raising=False)
    monkeypatch.setattr("sys.argv", ["start_drone1.py"])

    fake_app = MagicMock()
    fake_proc = MagicMock()
    fake_proc.poll.return_value = None
    fake_proc.pid = 9999

    with patch("subprocess.Popen", return_value=fake_proc) as mock_popen, \
         patch("start_drone1.wait_for_relay_ready"), \
         patch("start_drone1._is_udp_port_in_use", return_value=True), \
         patch("asyncio.run"), \
         patch("DroneOS.main.DroneOSApp", return_value=fake_app):
        start_drone1.main()

    assert mock_popen.call_count == 1


def test_sim_relay_and_gfs_deliver_live_detection_over_ws(tmp_path: Path):
    ws_port = _free_tcp_port()
    relay_udp_port = _free_udp_port()
    gfs_inbox_port = _free_udp_port()
    gfs_ack_port = _free_udp_port()
    gfs_db = tmp_path / "gfs.db"
    gfs_lock = tmp_path / "gfs.lock"
    ack_db = tmp_path / "relay_acks_drone1.db"

    env = os.environ.copy()
    env.pop("DRONE_NET_SECRET", None)
    env.pop("RELAY_AUTH_TOKEN", None)
    env["PYTHONPATH"] = str(REPO_ROOT)

    relay_proc = subprocess.Popen(
        [
            sys.executable,
            "-u",
            str(REPO_ROOT / "relay" / "relay.py"),
            "--ws-host",
            "127.0.0.1",
            "--ws-port",
            str(ws_port),
            "--udp-bind-host",
            "127.0.0.1",
            "--udp-bind-port",
            str(relay_udp_port),
            "--udp-target-host",
            "127.0.0.1",
            "--udp-target-port",
            str(_free_udp_port()),
            "--relay-ack-db",
            str(ack_db),
            "--gfs-db-path",
            str(gfs_db),
            "--allow-duplicate-ips",
        ],
        env=env,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )

    gfs_env = env.copy()
    gfs_env["GFS_DB_PATH"] = str(gfs_db)
    gfs_env["GFS_LOCK_PATH"] = str(gfs_lock)
    gfs_env["GFS_INBOX_UDP_PORT"] = str(gfs_inbox_port)
    gfs_env["GFS_ACK_UDP_PORT"] = str(gfs_ack_port)
    gfs_env["GFS_OUTBOX_TARGETS"] = f"127.0.0.1:{relay_udp_port}"
    gfs_env["GFS_BATCH_INTERVAL_MS"] = "100"

    gfs_proc = subprocess.Popen(
        [sys.executable, "-u", "-m", "gfs.service"],
        env=gfs_env,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )

    async def _run_client():
        # Wait for relay WS port
        deadline = time.monotonic() + 10.0
        ws = None
        while time.monotonic() < deadline:
            try:
                ws = await websockets.connect(f"ws://127.0.0.1:{ws_port}")
                break
            except Exception:
                await asyncio.sleep(0.1)
        assert ws is not None, "Relay WebSocket failed to accept connection"

        try:
            # Wait for GFS process to bind its inbox UDP port before sending
            import start_drone1
            bind_deadline = time.monotonic() + 10.0
            while time.monotonic() < bind_deadline:
                if start_drone1._is_udp_port_in_use(gfs_inbox_port):
                    break
                await asyncio.sleep(0.1)
            assert start_drone1._is_udp_port_in_use(gfs_inbox_port), "GFS inbox port did not bind in time"
            det_pkt = {
                "msg_type": "detection",
                "sender_id": "drone1",
                "drone_session_id": "sess-1",
                "session_generation": 1,
                "frame_id": 1,
                "timestamp": time.time(),
                "detections": [
                    {
                        "id": "drone1-s1-g0001",
                        "label": "rubbish",
                        "confidence": 0.88,
                        "lat": 47.6415,
                        "lon": -122.1401,
                        "hits": 2,
                        "status": "new",
                        "altitude_agl": 6.0,
                    }
                ],
            }
            sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
            try:
                sock.sendto(json.dumps(det_pkt).encode("utf-8"), ("127.0.0.1", gfs_inbox_port))
            finally:
                sock.close()

            live_msg = None
            recv_deadline = time.monotonic() + 8.0
            while time.monotonic() < recv_deadline:
                remaining = max(0.1, recv_deadline - time.monotonic())
                raw = await asyncio.wait_for(ws.recv(), timeout=remaining)
                parsed = json.loads(raw)
                if parsed.get("msg_type") == "detection" and parsed.get("sender_id") == "gfs":
                    live_msg = parsed
                    break
            assert live_msg is not None, "Did not receive live GFS detection over WebSocket"
            assert live_msg["detections"][0]["global_id"].startswith("G-")
            assert isinstance(live_msg.get("event_seq"), int)
        finally:
            await ws.close()

    try:
        asyncio.run(_run_client())
    finally:
        for proc in (gfs_proc, relay_proc):
            proc.terminate()
            try:
                proc.wait(timeout=5.0)
            except subprocess.TimeoutExpired:
                proc.kill()
