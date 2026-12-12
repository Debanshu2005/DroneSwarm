import asyncio
import json
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock

from gfs.database import get_db, init_db
from gfs.models import GlobalObject
from gfs.outbox import enqueue_global_object_event
from relay.relay import UdpWebsocketRelay


def test_outbox_event_seq_orders_against_snapshot_watermark(tmp_path: Path):
    db_path = tmp_path / "gfs.db"
    init_db(str(db_path))

    g1 = GlobalObject(
        global_id="G-0001",
        label="rubbish",
        status="ACTIVE",
        lat=47.64,
        lon=-122.14,
        alt=0.0,
        east_m=0.0,
        north_m=0.0,
        cov_xx=1.0,
        cov_yy=1.0,
        cov_xy=0.0,
        confidence=0.88,
        first_seen_ms=1000,
        last_seen_ms=1000,
        observation_count=2,
        source_count=2,
        source_estimates={"drone1": {"lat": 47.64, "lon": -122.14}},
        version=1,
        lifecycle_state="CONFIRMED",
    )
    with get_db(str(db_path)) as con:
        evt_id_1 = enqueue_global_object_event(con, g1, now_ms=1000)
        row1 = con.execute("SELECT rowid, payload FROM gfs_outbox_events WHERE id = ?", (evt_id_1,)).fetchone()
        p1 = json.loads(row1["payload"])
        assert p1["event_id"] == evt_id_1
        assert isinstance(p1["event_seq"], int)
        assert p1["event_seq"] == int(row1["rowid"])

    relay = UdpWebsocketRelay(
        ws_port=0,
        udp_bind_port=0,
        gfs_db_path=str(db_path),
        relay_ack_db=str(tmp_path / "relay_acks.db"),
    )
    ws = MagicMock()
    ws.send = AsyncMock()
    asyncio.run(relay._handle_gfs_snapshot_request(ws, {"type": "gfs_snapshot_request", "request_id": "req-1"}))
    snap = json.loads(ws.send.call_args[0][0])
    watermark = snap["watermark_event_id"]
    assert isinstance(watermark, int)
    assert watermark == p1["event_seq"]

    # A second event enqueued after the snapshot must have event_seq > watermark
    with get_db(str(db_path)) as con:
        evt_id_2 = enqueue_global_object_event(con, g1, now_ms=2000)
        row2 = con.execute("SELECT rowid, payload FROM gfs_outbox_events WHERE id = ?", (evt_id_2,)).fetchone()
        p2 = json.loads(row2["payload"])
        assert p2["event_seq"] > watermark
