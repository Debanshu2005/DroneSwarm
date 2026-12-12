import asyncio
import json
import sqlite3
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock

from DroneOS.perception.aggregator import GeoreferencedDetection, TrackAggregator
from gfs.database import get_db, init_db
from relay.relay import UdpWebsocketRelay


def test_relay_has_broadcast_to_websockets():
    relay = UdpWebsocketRelay(ws_port=0, udp_bind_port=0)
    assert hasattr(relay, "broadcast_to_websockets") and callable(relay.broadcast_to_websockets)

    ws1 = MagicMock()
    ws1.send = AsyncMock()
    ws2 = MagicMock()
    ws2.send = AsyncMock()
    relay.clients = {ws1, ws2}

    payload = {"type": "gfs_snapshot_response", "cleared": True}
    asyncio.run(relay.broadcast_to_websockets(payload))

    ws1.send.assert_awaited_once()
    ws2.send.assert_awaited_once()
    assert json.loads(ws1.send.call_args[0][0])["cleared"] is True


def test_relay_clear_monotonic_revision_cleared_flag_and_clears_inbox_and_drones(tmp_path: Path):
    db_path = tmp_path / "gfs.db"
    init_db(str(db_path))
    with get_db(str(db_path)) as con:
        con.execute(
            """INSERT INTO global_objects (
                global_id, label, status, lat, lon, alt, east_m, north_m,
                cov_xx, cov_yy, cov_xy, confidence,
                observation_count, source_count, version, first_seen_ms, last_seen_ms,
                source_estimates_json
            ) VALUES ('G-0001', 'rubbish', 'ACTIVE', 47.64, -122.14, 0.0, 0.0, 0.0, 1.0, 1.0, 0.0, 0.85, 2, 2, 3, 1000, 2000, '{}')"""
        )
        con.execute(
            """INSERT INTO inbox_packets (
                packet_id, drone_id, drone_session_id, session_generation,
                received_at_ms, item_count, packet_status
            ) VALUES ('pkt-1', 'drone1', 's1', 1, 1000, 1, 'RECEIVED')"""
        )
        con.execute(
            """INSERT INTO inbox_packet_items (
                packet_id, item_index, obs_id, payload_hash, raw_payload, disposition
            ) VALUES ('pkt-1', 0, 'obs-1', 'h1', '{}', 'PENDING')"""
        )
        con.execute(
            """INSERT INTO deferred_observations (
                obs_id, packet_id, raw_payload, defer_reason, created_at_ms, expires_at_ms
            ) VALUES ('obs-1', 'pkt-1', '{}', 'AMBIGUOUS_CLIQUE', 1000, 60000)"""
        )
        con.commit()

    relay = UdpWebsocketRelay(ws_port=0, udp_bind_port=0, udp_target_port=14550, gfs_db_path=str(db_path))
    ws = MagicMock()
    ws.send = AsyncMock()
    relay.clients = {ws}

    sent_udp = []
    relay.transport = MagicMock()
    relay.transport.sendto = MagicMock(side_effect=lambda data, addr: sent_udp.append((json.loads(data.decode()), addr)))

    asyncio.run(relay._handle_gfs_clear_request(ws, {"type": "gfs_clear_request"}))

    # 1. Broadcasted clear snapshot must have cleared=True and monotonic revision (NOT wall-clock ms)
    ws.send.assert_awaited_once()
    msg = json.loads(ws.send.call_args[0][0])
    assert msg.get("cleared") is True
    rev = msg.get("snapshot_revision")
    assert isinstance(rev, int)
    assert 1 <= rev < 1_000_000_000  # must not be ~1.7e12 epoch ms

    # 2. Subsequent snapshot request on empty DB must return >= rev (monotonic across clear)
    ws_snap = MagicMock()
    ws_snap.send = AsyncMock()
    asyncio.run(relay._handle_gfs_snapshot_request(ws_snap, {"type": "gfs_snapshot_request", "request_id": "r1"}))
    snap_msg = json.loads(ws_snap.send.call_args[0][0])
    assert snap_msg["snapshot_revision"] >= rev

    # 3. DB tables including inbox and deferred_observations must be empty
    with sqlite3.connect(str(db_path)) as con:
        for tbl in ("global_objects", "gfs_outbox_events", "deferred_observations", "inbox_packet_items", "inbox_packets"):
            cnt = con.execute(f"SELECT COUNT(*) FROM {tbl}").fetchone()[0]
            assert cnt == 0, f"{tbl} should be empty after clear, got {cnt}"

    # 4. Relay must forward perception_clear to drones
    msg_types = [pkt.get("msg_type") for pkt, _ in sent_udp]
    assert "gfs_clear" in msg_types
    assert "perception_clear" in msg_types


def test_aggregator_clear_allows_re_detection():
    agg = TrackAggregator(
        drone_id="drone1",
        min_hits=1,
        min_temporal_separation_s=0.0,
        min_drone_displacement_m=0.0,
        gps_sigma_m=0.0,
        session_generation=1,
    )
    det = GeoreferencedDetection(label="rubbish", confidence=0.85, lat=47.64, lon=-122.14)
    emitted1 = agg.update([det], now=100.0)
    assert len(emitted1) == 1
    assert hasattr(agg, "clear") and callable(agg.clear)
    agg.clear()
    assert len(agg.tracks) == 0
    emitted2 = agg.update([det], now=101.0)
    assert len(emitted2) == 1
    assert emitted2[0].status == "new"
    assert emitted2[0].id != emitted1[0].id
