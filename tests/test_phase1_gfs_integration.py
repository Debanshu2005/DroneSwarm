import asyncio
import json
import math
import socket
import time
from pathlib import Path

import pytest

from DroneOS.shared.config.models import PerceptionConfig
from gfs.config import GFSConfig
from gfs.database import get_db
from gfs.service import GFSService
from relay.relay import UdpWebsocketRelay


def test_1a_perception_config_has_gfs_fields():
    cfg = PerceptionConfig()
    assert cfg.gfs_host == "255.255.255.255"
    assert cfg.gfs_port == 41458


def test_1b_gfs_config_has_outbox_targets():
    cfg = GFSConfig()
    assert isinstance(cfg.outbox_targets, list)
    assert "127.0.0.1:14551" in cfg.outbox_targets


def test_1c_start_scripts_use_shared_gfs_db():
    repo_root = Path(__file__).resolve().parents[1]
    for i in range(1, 5):
        txt = (repo_root / f"start_drone{i}.py").read_text(encoding="utf-8")
        assert '"--gfs-db-path", os.environ.get("GFS_DB_PATH", "data/gfs.db")' in txt
        assert f"gfs_drone{i}.db" not in txt


def test_1d_reference_origin_airsim_10m_accuracy_and_persistence(tmp_path, monkeypatch):
    monkeypatch.delenv("GFS_REF_ORIGIN_LAT", raising=False)
    monkeypatch.delenv("GFS_REF_ORIGIN_LON", raising=False)
    db_path = str(tmp_path / "gfs_origin.db")
    lock_path = str(tmp_path / "gfs_origin.lock")
    cfg = GFSConfig(db_path=db_path, lock_path=lock_path, ref_origin_lat=None, ref_origin_lon=None)
    svc = GFSService(cfg)

    base_lat, base_lon = 47.641468, -122.140165
    dlat_10m = 10.0 / 111111.0
    now_ms = int(time.time() * 1000)

    with get_db(db_path) as con:
        from gfs.inbox import ingest_raw_packet
        ingest_raw_packet(
            con,
            {
                "sender_id": "drone1",
                "drone_session_id": "s1",
                "session_generation": 1,
                "frame_id": 1,
                "detections": [
                    {"id": "d1-g1", "lat": base_lat, "lon": base_lon, "alt": 0.0, "confidence": 0.85, "label": "rubbish"},
                ],
            },
            svc.config,
            now_ms=now_ms,
        )
        ingest_raw_packet(
            con,
            {
                "sender_id": "drone2",
                "drone_session_id": "s2",
                "session_generation": 1,
                "frame_id": 1,
                "detections": [
                    {"id": "d2-g1", "lat": base_lat + dlat_10m, "lon": base_lon, "alt": 0.0, "confidence": 0.85, "label": "rubbish"},
                ],
            },
            svc.config,
            now_ms=now_ms,
        )

    svc.process_fusion_batch(now_ms=now_ms)
    with get_db(db_path) as con:
        rows = con.execute("SELECT east_m, north_m FROM global_objects ORDER BY first_seen_ms").fetchall()
        assert len(rows) == 2
        dist = math.hypot(rows[1]["east_m"] - rows[0]["east_m"], rows[1]["north_m"] - rows[0]["north_m"])
        assert abs(dist - 10.0) <= 0.2

    # Restart keeps persisted origin
    svc2 = GFSService(GFSConfig(db_path=db_path, lock_path=lock_path, ref_origin_lat=None, ref_origin_lon=None))
    assert abs(svc2.config.ref_origin_lat - base_lat) < 1e-6
    assert abs(svc2.config.ref_origin_lon - base_lon) < 1e-6


def test_1e_install_sh_and_requirements_edge():
    repo_root = Path(__file__).resolve().parents[1]
    install_txt = (repo_root / "deploy" / "install.sh").read_text(encoding="utf-8")
    assert "phoneos-gfs.service" in install_txt
    edge_txt = (repo_root / "requirements-edge.txt").read_text(encoding="utf-8")
    assert "scipy" in edge_txt.lower()


def test_1f_single_drone_high_conf_stays_provisional_and_never_expires(tmp_path):
    db_path = str(tmp_path / "gfs_single.db")
    lock_path = str(tmp_path / "gfs_single.lock")
    cfg = GFSConfig(db_path=db_path, lock_path=lock_path, ref_origin_lat=47.64, ref_origin_lon=-122.14)
    svc = GFSService(cfg)
    t0 = 1_700_000_000_000

    with get_db(db_path) as con:
        from gfs.inbox import ingest_raw_packet
        ingest_raw_packet(
            con,
            {
                "sender_id": "drone1",
                "drone_session_id": "s1",
                "session_generation": 1,
                "frame_id": 1,
                "detections": [
                    {"id": "d1-g1", "lat": 47.64, "lon": -122.14, "alt": 0.0, "confidence": 0.90, "label": "rubbish"},
                ],
            },
            svc.config,
            now_ms=t0,
        )
    svc.process_fusion_batch(now_ms=t0)

    # Advance > 5 minutes (6 minutes)
    svc.process_fusion_batch(now_ms=t0 + 360_000)

    with get_db(db_path) as con:
        row = con.execute("SELECT lifecycle_state, provisional_reason, status, expires_at_ms FROM global_objects").fetchone()
        assert row is not None
        assert row["status"] == "ACTIVE"
        assert row["lifecycle_state"] == "PROVISIONAL"
        assert row["provisional_reason"] == "SINGLE_DRONE"
        assert row["expires_at_ms"] is None


@pytest.mark.asyncio
async def test_1g_and_end_to_end_udp_ws_two_drones_confirm_and_one_drone_provisional(tmp_path):
    import websockets

    # Pick free ports
    def _free_udp():
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
        s.close()
        return port

    def _free_tcp():
        s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
        s.close()
        return port

    inbox_port = _free_udp()
    relay_udp_port = _free_udp()
    ack_port = _free_udp()
    ws_port = _free_tcp()
    db_path = str(tmp_path / "gfs_e2e.db")
    lock_path = str(tmp_path / "gfs_e2e.lock")

    cfg = GFSConfig(
        db_path=db_path,
        lock_path=lock_path,
        inbox_udp_port=inbox_port,
        outbox_udp_port=relay_udp_port,
        outbox_targets=[f"127.0.0.1:{relay_udp_port}"],
        ack_udp_port=ack_port,
        ref_origin_lat=47.64,
        ref_origin_lon=-122.14,
    )
    svc = GFSService(cfg)
    assert getattr(svc, "gfs_instance_id", None)
    svc._ensure_sockets()

    relay = UdpWebsocketRelay(
        ws_host="127.0.0.1",
        ws_port=ws_port,
        udp_bind_host="127.0.0.1",
        udp_bind_port=relay_udp_port,
        udp_target_host="127.0.0.1",
        udp_target_port=_free_udp(),
        gfs_ack_port=ack_port,
        relay_ack_db=str(tmp_path / "acks.db"),
        gfs_db_path=db_path,
    )

    relay_task = asyncio.create_task(relay.start())
    await asyncio.sleep(0.2)

    try:
        async with websockets.connect(f"ws://127.0.0.1:{ws_port}") as ws:
            # Send two drones' detections over real UDP to GFS inbox
            sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
            for did in ("drone1", "drone2"):
                pkt = {
                    "msg_type": "detection",
                    "sender_id": did,
                    "drone_session_id": f"sess-{did}",
                    "session_generation": 1,
                    "frame_id": 1,
                    "detections": [
                        {"id": f"{did}-g1", "lat": 47.64, "lon": -122.14, "alt": 0.0, "confidence": 0.85, "label": "rubbish"}
                    ],
                }
                sock.sendto(json.dumps(pkt).encode("utf-8"), ("127.0.0.1", inbox_port))
            sock.close()

            # Step GFS UDP + fusion + outbox once via helper
            svc.poll_once(now_ms=int(time.time() * 1000))

            received = []
            deadline = time.monotonic() + 3.0
            while time.monotonic() < deadline:
                try:
                    raw = await asyncio.wait_for(ws.recv(), timeout=0.5)
                    msg = json.loads(raw)
                    if msg.get("msg_type") == "detection":
                        received.append(msg)
                        if any(d.get("lifecycle_state") == "CONFIRMED" and str(d.get("id", "")).startswith("G-") for d in msg.get("detections", [])):
                            break
                except asyncio.TimeoutError:
                    svc.poll_once(now_ms=int(time.time() * 1000))

            assert any(
                d.get("lifecycle_state") == "CONFIRMED" and str(d.get("id", "")).startswith("G-")
                for m in received
                for d in m.get("detections", [])
            )

            # Second object: single drone at conf=0.90 -> PROVISIONAL and persists > 5 min
            sock2 = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
            sock2.sendto(
                json.dumps({
                    "msg_type": "detection",
                    "sender_id": "drone1",
                    "drone_session_id": "sess-drone1",
                    "session_generation": 1,
                    "frame_id": 2,
                    "detections": [
                        {"id": "drone1-g2", "lat": 47.641, "lon": -122.14, "alt": 0.0, "confidence": 0.90, "label": "rubbish"}
                    ],
                }).encode("utf-8"),
                ("127.0.0.1", inbox_port),
            )
            sock2.close()

            t_now = int(time.time() * 1000)
            svc.poll_once(now_ms=t_now)
            prov_msgs = []
            deadline2 = time.monotonic() + 3.0
            while time.monotonic() < deadline2:
                try:
                    raw = await asyncio.wait_for(ws.recv(), timeout=0.4)
                    msg = json.loads(raw)
                    if msg.get("msg_type") == "detection" and any(
                        d.get("lifecycle_state") == "PROVISIONAL" and str(d.get("id", "")).startswith("G-")
                        for d in msg.get("detections", [])
                    ):
                        prov_msgs.append(msg)
                        break
                except asyncio.TimeoutError:
                    svc.poll_once(now_ms=t_now)
            assert len(prov_msgs) >= 1

            # > 5 minutes later (360s) -> still ACTIVE and PROVISIONAL in GFS
            svc.process_fusion_batch(now_ms=t_now + 360_000)
            with get_db(db_path) as con:
                prov_row = con.execute(
                    "SELECT status, lifecycle_state FROM global_objects WHERE lifecycle_state = 'PROVISIONAL'"
                ).fetchone()
                assert prov_row is not None
                assert prov_row["status"] == "ACTIVE"
    finally:
        svc.close_sockets()
        relay_task.cancel()
        try:
            await relay_task
        except asyncio.CancelledError:
            pass


def test_two_gfs_instances_and_hmac_verification(tmp_path, monkeypatch):
    """Two GFS instances receive the same detections and enforce DRONE_NET_SECRET."""
    monkeypatch.setenv("DRONE_NET_SECRET", "phase1-test-secret-key")
    import hashlib
    import hmac as hmac_mod

    def _free_udp():
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
        s.close()
        return port

    p1_in, p1_out = _free_udp(), _free_udp()
    p2_in, p2_out = _free_udp(), _free_udp()
    svc1 = GFSService(GFSConfig(
        db_path=str(tmp_path / "gfs1.db"),
        lock_path=str(tmp_path / "gfs1.lock"),
        inbox_udp_port=p1_in,
        outbox_targets=[f"127.0.0.1:{p1_out}"],
        ack_udp_port=_free_udp(),
        ref_origin_lat=47.64,
        ref_origin_lon=-122.14,
    ))
    svc2 = GFSService(GFSConfig(
        db_path=str(tmp_path / "gfs2.db"),
        lock_path=str(tmp_path / "gfs2.lock"),
        inbox_udp_port=p2_in,
        outbox_targets=[f"127.0.0.1:{p2_out}"],
        ack_udp_port=_free_udp(),
        ref_origin_lat=47.64,
        ref_origin_lon=-122.14,
    ))
    assert svc1.gfs_instance_id != svc2.gfs_instance_id
    svc1._ensure_sockets()
    svc2._ensure_sockets()

    out_rx = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    out_rx.bind(("127.0.0.1", p1_out))
    out_rx.settimeout(1.0)

    try:
        tx = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        # Unsigned packet must be dropped when DRONE_NET_SECRET is set
        unsigned = {
            "msg_type": "detection",
            "sender_id": "drone1",
            "drone_session_id": "s1",
            "session_generation": 1,
            "frame_id": 1,
            "detections": [{"id": "d1-g1", "lat": 47.64, "lon": -122.14, "confidence": 0.8, "label": "rubbish"}],
        }
        tx.sendto(json.dumps(unsigned).encode("utf-8"), ("127.0.0.1", p1_in))
        svc1.poll_once(now_ms=1000)
        with get_db(svc1.config.db_path) as con:
            assert con.execute("SELECT COUNT(*) FROM global_objects").fetchone()[0] == 0

        # Signed packet is accepted by both GFS instances and outbox emits signed event
        payload_bytes = json.dumps(unsigned, sort_keys=True, separators=(",", ":")).encode("utf-8")
        signed = dict(unsigned)
        signed["hmac_sig"] = hmac_mod.new(b"phase1-test-secret-key", payload_bytes, hashlib.sha256).hexdigest()
        for port in (p1_in, p2_in):
            tx.sendto(json.dumps(signed).encode("utf-8"), ("127.0.0.1", port))
        tx.close()

        svc1.poll_once(now_ms=2000)
        svc2.poll_once(now_ms=2000)

        with get_db(svc1.config.db_path) as con1, get_db(svc2.config.db_path) as con2:
            assert con1.execute("SELECT COUNT(*) FROM global_objects").fetchone()[0] == 1
            assert con2.execute("SELECT COUNT(*) FROM global_objects").fetchone()[0] == 1

        raw_out, _ = out_rx.recvfrom(65535)
        out_msg = json.loads(raw_out.decode("utf-8"))
        assert out_msg["gfs_instance_id"] == svc1.gfs_instance_id
        assert "hmac_sig" in out_msg
    finally:
        out_rx.close()
        svc1.close_sockets()
        svc2.close_sockets()
