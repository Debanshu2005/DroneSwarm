import asyncio
import time
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest

from DroneOS.adapters.px4_adapter import PX4FlightController
from DroneOS.core.command_handler import CommandHandler
from DroneOS.core.flight_manager import FlightManager
from DroneOS.core.flight_pipeline import FlightPipeline
from DroneOS.core.flight_state import FlightStateStore
from DroneOS.core.intents import FlightIntent, IntentAction, IntentSource
from DroneOS.core.terminal_controller import TerminalController
from DroneOS.shared.config.models import FlightConfig
from DroneOS.shared.protocol.messages import CommandAction, ControlMessage


def _make_cfg(**overrides):
    kwargs = dict(
        adapter_type="px4",
        px4_connection_string="udp://:14540",
        airsim_host="127.0.0.1",
        airsim_port=41451,
        vehicle_name="Drone1",
        takeoff_altitude=2.0,
        max_velocity=5.0,
        pipeline_hz=20.0,
    )
    kwargs.update(overrides)
    return FlightConfig(**kwargs)


def _make_takeoff_adapter(cfg=None, *, gps_fix="FIX_3D", gps_valid=True, local_pos_valid=False):
    cfg = cfg or _make_cfg()
    adapter = PX4FlightController("drone1", cfg)
    adapter._connected = True
    now = time.monotonic()
    adapter._armed_ts = now
    adapter._flight_mode_ts = now
    adapter._altitude_ts = now
    adapter._landed_state_ts = now
    adapter._telemetry.armed_state = "ARMED"
    adapter._telemetry.flight_mode = "GUIDED"
    adapter._telemetry.altitude = 0.0
    adapter._telemetry.landed_state = "ON_GROUND"
    adapter._telemetry.gps_valid = gps_valid
    adapter._gps_fix_type = gps_fix
    adapter._gps_info_ts = now if gps_fix is not None else 0.0
    adapter._telemetry.local_pos_valid = local_pos_valid
    adapter._health_ts = now if local_pos_valid else 0.0
    adapter.client = SimpleNamespace(
        offboard=SimpleNamespace(
            is_active=AsyncMock(return_value=False),
            stop=AsyncMock(),
            start=AsyncMock(),
            set_velocity_body=AsyncMock(),
        ),
        action=SimpleNamespace(
            set_takeoff_altitude=AsyncMock(),
            takeoff=AsyncMock(),
            land=AsyncMock(),
        ),
    )
    return adapter


# 1. Formation ImportError across all four packages
def test_compute_min_formation_spacing_available_in_all_packages():
    import DroneOS.core.formation_manager as fm0
    import DroneOS1.core.formation_manager as fm1
    import DroneOS2.core.formation_manager as fm2
    import DroneOS3.core.formation_manager as fm3
    import DroneOS1.core.flight_manager  # noqa: F401
    import DroneOS2.core.flight_manager  # noqa: F401
    import DroneOS3.core.flight_manager  # noqa: F401

    cfg = _make_cfg()
    expected = fm0.compute_min_formation_spacing(cfg)
    assert expected == pytest.approx(12.0)
    for mod in (fm1, fm2, fm3):
        assert mod.compute_min_formation_spacing(cfg) == pytest.approx(expected)


# 2a. Stage 1 timeout triggers flight_manager.land() and does not cancel LAND
@pytest.mark.asyncio
async def test_takeoff_stage1_timeout_triggers_land_without_cancelling_land():
    cfg = _make_cfg()
    adapter = _make_takeoff_adapter(cfg)
    store = FlightStateStore()
    fm = FlightManager(adapter, store)
    de = SimpleNamespace(evaluate_tick=AsyncMock())
    pipeline = FlightPipeline(store, adapter, cfg, de)
    ch = CommandHandler("drone1", MagicMock(is_failsafe_active=False), adapter, MagicMock(last_heartbeat_time=None))
    ch.takeoff_confirm_timeout_s = 0.2
    ch.takeoff_climb_timeout_s = 0.2
    ch.flight_manager = fm

    stages = []
    ch._send_lifecycle = lambda _s, _a, stage, reason=None, cmd_id=None: stages.append((stage, reason))
    pipeline.on_intent_dispatched = ch.on_pipeline_intent_dispatched
    pipeline.on_intent_result = ch.on_pipeline_intent_result
    ch.register_handler(CommandAction.TAKEOFF, fm.takeoff)

    pipe_task = asyncio.create_task(pipeline.run_pipeline_loop())
    try:
        msg = ControlMessage(
            sender_id="gs1",
            target_id="drone1",
            timestamp=1.0,
            action=CommandAction.TAKEOFF,
            params={"altitude_m": 2.0},
            cmd_id="cmd-stage1-timeout",
        )
        ok = await ch.handle_command(msg)
        assert ok is False
        assert stages[-1][0] == "FAILED"
        assert "no liftoff" in (stages[-1][1] or "")
        assert store.is_takeoff_held() is False
        for _ in range(25):
            if adapter.client.action.land.await_count >= 1:
                break
            await asyncio.sleep(0.02)
        adapter.client.action.land.assert_awaited()
    finally:
        pipeline.stop()
        try:
            await asyncio.wait_for(pipe_task, timeout=2.0)
        except asyncio.CancelledError:
            pass


# 2b. Stage 2 timeout (IN_AIR alone does not release hold; <90% alt triggers land)
@pytest.mark.asyncio
async def test_takeoff_stage2_timeout_on_insufficient_climb_triggers_land():
    cfg = _make_cfg()
    adapter = _make_takeoff_adapter(cfg)
    store = FlightStateStore()
    fm = FlightManager(adapter, store)
    de = SimpleNamespace(evaluate_tick=AsyncMock())
    pipeline = FlightPipeline(store, adapter, cfg, de)
    ch = CommandHandler("drone1", MagicMock(is_failsafe_active=False), adapter, MagicMock(last_heartbeat_time=None))
    ch.takeoff_confirm_timeout_s = 0.25
    ch.takeoff_climb_timeout_s = 0.25
    ch.flight_manager = fm

    stages = []
    ch._send_lifecycle = lambda _s, _a, stage, reason=None, cmd_id=None: stages.append((stage, reason))

    async def on_disp(intent):
        await CommandHandler.on_pipeline_intent_dispatched(ch, intent)
        # Liftoff detected (IN_AIR), but altitude stalls at 0.8m (< 90% of 2.0m = 1.8m)
        adapter._telemetry.landed_state = "IN_AIR"
        adapter._landed_state_ts = time.monotonic()
        adapter._telemetry.altitude = 0.8
        adapter._altitude_ts = time.monotonic()

    pipeline.on_intent_dispatched = on_disp
    pipeline.on_intent_result = ch.on_pipeline_intent_result
    ch.register_handler(CommandAction.TAKEOFF, fm.takeoff)

    pipe_task = asyncio.create_task(pipeline.run_pipeline_loop())
    try:
        msg = ControlMessage(
            sender_id="gs1",
            target_id="drone1",
            timestamp=1.0,
            action=CommandAction.TAKEOFF,
            params={"altitude_m": 2.0},
            cmd_id="cmd-stage2-timeout",
        )
        ok = await ch.handle_command(msg)
        assert ok is False
        assert stages[-1][0] == "FAILED"
        assert "90%" in (stages[-1][1] or "")
        assert store.is_takeoff_held() is False
        for _ in range(25):
            if adapter.client.action.land.await_count >= 1:
                break
            await asyncio.sleep(0.02)
        adapter.client.action.land.assert_awaited()
    finally:
        pipeline.stop()
        try:
            await asyncio.wait_for(pipe_task, timeout=2.0)
        except asyncio.CancelledError:
            pass


# 2c. LAND preempts takeoff during Stage 2
@pytest.mark.asyncio
async def test_land_preempts_takeoff_during_stage2_monitor():
    cfg = _make_cfg()
    adapter = _make_takeoff_adapter(cfg)
    store = FlightStateStore()
    fm = FlightManager(adapter, store)
    de = SimpleNamespace(evaluate_tick=AsyncMock())
    pipeline = FlightPipeline(store, adapter, cfg, de)
    ch = CommandHandler("drone1", MagicMock(is_failsafe_active=False), adapter, MagicMock(last_heartbeat_time=None))
    ch.takeoff_confirm_timeout_s = 2.0
    ch.takeoff_climb_timeout_s = 5.0
    ch.flight_manager = fm

    dispatched = asyncio.Event()
    orig_disp = ch.on_pipeline_intent_dispatched

    async def on_disp(intent):
        await orig_disp(intent)
        if intent.action == IntentAction.TAKEOFF:
            adapter._telemetry.landed_state = "IN_AIR"
            adapter._landed_state_ts = time.monotonic()
            adapter._telemetry.altitude = 0.7
            adapter._altitude_ts = time.monotonic()
            dispatched.set()

    pipeline.on_intent_dispatched = on_disp
    pipeline.on_intent_result = ch.on_pipeline_intent_result
    ch.register_handler(CommandAction.TAKEOFF, fm.takeoff)
    ch.register_handler(CommandAction.LAND, fm.land)

    pipe_task = asyncio.create_task(pipeline.run_pipeline_loop())
    try:
        t_msg = ControlMessage(
            sender_id="gs1",
            target_id="drone1",
            timestamp=1.0,
            action=CommandAction.TAKEOFF,
            params={"altitude_m": 2.0},
            cmd_id="cmd-stage2-takeoff",
        )
        t_task = asyncio.create_task(ch.handle_command(t_msg))
        await asyncio.wait_for(dispatched.wait(), timeout=2.0)
        await asyncio.sleep(0.15)
        assert store.is_takeoff_held() is True

        l_msg = ControlMessage(
            sender_id="gs1",
            target_id="drone1",
            timestamp=2.0,
            action=CommandAction.LAND,
            params={},
            cmd_id="cmd-stage2-land",
        )
        assert await asyncio.wait_for(ch.handle_command(l_msg), timeout=2.0) is True
        assert await asyncio.wait_for(t_task, timeout=2.0) is False
        adapter.client.action.land.assert_awaited()
    finally:
        pipeline.stop()
        try:
            await asyncio.wait_for(pipe_task, timeout=2.0)
        except asyncio.CancelledError:
            pass


# 3. flight_manager.takeoff() aborts mission, clears formation/mission intents, no landing latch
@pytest.mark.asyncio
async def test_flight_manager_takeoff_clears_mission_and_formation_without_landing_latch():
    store = FlightStateStore()
    store.set_landing_latch(30.0)
    store.submit_intent(FlightIntent(IntentSource.FORMATION, IntentAction.GOTO, ttl_seconds=10.0, params={"lat": 1.0, "lon": 2.0, "alt": 3.0}))
    store.submit_intent(FlightIntent(IntentSource.MISSION, IntentAction.GOTO, ttl_seconds=10.0, params={"lat": 4.0, "lon": 5.0, "alt": 6.0}))

    fm = FlightManager(MagicMock(config=_make_cfg()), store)
    fm.formation_params = {"type": "V", "spacing": 10.0}
    fm.mission_manager = MagicMock()

    assert await fm.takeoff({"altitude_m": 2.5}) is True
    fm.mission_manager.abort_mission.assert_called_once()
    assert fm.formation_params is None
    intents = store.get_intents()
    assert IntentSource.FORMATION not in intents
    assert IntentSource.MISSION not in intents
    assert store.is_landing_latched() is False


# 4. px4_adapter.takeoff() GPS 3D+, local position only, 2D only, neither, and status_text
@pytest.mark.asyncio
async def test_px4_takeoff_with_3d_gps_uses_guided_action_takeoff():
    adapter = _make_takeoff_adapter(gps_fix="FIX_3D", gps_valid=True, local_pos_valid=False)
    assert await adapter.takeoff(2.0) is True
    adapter.client.action.set_takeoff_altitude.assert_awaited_once_with(2.0)
    adapter.client.action.takeoff.assert_awaited_once()
    adapter.client.offboard.start.assert_not_awaited()


@pytest.mark.asyncio
async def test_px4_takeoff_with_local_position_only_uses_guided_action_takeoff():
    adapter = _make_takeoff_adapter(gps_fix=None, gps_valid=False, local_pos_valid=True)
    assert await adapter.takeoff(2.0) is True
    adapter.client.action.set_takeoff_altitude.assert_awaited_once_with(2.0)
    adapter.client.action.takeoff.assert_awaited_once()
    adapter.client.offboard.start.assert_not_awaited()
    adapter.client.offboard.set_velocity_body.assert_not_awaited()


@pytest.mark.asyncio
async def test_px4_takeoff_rejects_2d_gps_only_and_neither_and_surfaces_status_text():
    # 2D fix alone without local position must reject
    adapter_2d = _make_takeoff_adapter(gps_fix="FIX_2D", gps_valid=True, local_pos_valid=False)
    with pytest.raises(RuntimeError, match="2D GPS fix is insufficient"):
        await adapter_2d.takeoff(2.0)
    adapter_2d.client.action.takeoff.assert_not_awaited()

    # Neither fresh 3D GPS nor fresh valid local position must reject
    adapter_none = _make_takeoff_adapter(gps_fix=None, gps_valid=False, local_pos_valid=False)
    with pytest.raises(RuntimeError, match="neither a fresh 3D GPS fix nor a fresh valid local position"):
        await adapter_none.takeoff(2.0)
    adapter_none.client.action.takeoff.assert_not_awaited()

    # ArduPilot refusal surfaces status_text
    adapter_refuse = _make_takeoff_adapter(gps_fix="FIX_3D", gps_valid=True)
    adapter_refuse._telemetry.status_text = "PreArm: Need 3D Fix"

    class FakeActionError(Exception):
        pass

    adapter_refuse.client.action.takeoff = AsyncMock(side_effect=FakeActionError("COMMAND_DENIED"))
    with pytest.raises(RuntimeError, match="PreArm: Need 3D Fix"):
        await adapter_refuse.takeoff(2.0)


# 5. TerminalController TAKEOFF_LAND arms first and skips hover delay on takeoff failure
@pytest.mark.asyncio
async def test_terminal_controller_takeoff_land_arms_first_and_skips_hover_on_fail(monkeypatch):
    fc = MagicMock()
    telemetry_state = SimpleNamespace(armed_state="DISARMED", altitude=0.0)

    async def get_tel():
        return telemetry_state

    fc.get_telemetry = get_tel

    ch = MagicMock()
    called_actions = []

    async def fake_handle(msg):
        called_actions.append(msg.action)
        if msg.action == CommandAction.ARM:
            telemetry_state.armed_state = "ARMED"
            return True
        if msg.action == CommandAction.TAKEOFF:
            return False
        return True

    ch.handle_command = fake_handle
    tc = TerminalController(ch, fc, "drone1")
    sleep_calls = []

    async def spy_sleep(dt):
        sleep_calls.append(dt)

    import DroneOS.core.terminal_controller as tc_mod
    monkeypatch.setattr(tc_mod.asyncio, "sleep", spy_sleep)

    from DroneOS.shared.nlp.trajectory_engine import ParsedTask, TaskAction
    task = ParsedTask(action=TaskAction.TAKEOFF_LAND, params={"h": 2.0}, raw_text="takeoff and land 2m")
    assert await tc._execute_task(task, "user1") is False
    assert called_actions == [CommandAction.ARM, CommandAction.TAKEOFF]
    assert 2.0 not in sleep_calls


# 6a. Pilot takeover during Stage 1 stops monitor immediately, skips LAND, releases hold
@pytest.mark.asyncio
async def test_pilot_takeover_in_stage1_stops_monitor_and_skips_land():
    cfg = _make_cfg()
    adapter = _make_takeoff_adapter(cfg)
    store = FlightStateStore()
    fm = FlightManager(adapter, store)
    de = SimpleNamespace(evaluate_tick=AsyncMock())
    pipeline = FlightPipeline(store, adapter, cfg, de)
    ch = CommandHandler("drone1", MagicMock(is_failsafe_active=False), adapter, MagicMock(last_heartbeat_time=None))
    ch.takeoff_confirm_timeout_s = 5.0
    ch.takeoff_climb_timeout_s = 5.0
    ch.flight_manager = fm

    stages = []
    ch._send_lifecycle = lambda _s, _a, stage, reason=None, cmd_id=None: stages.append((stage, reason))

    async def on_res(intent, success):
        await CommandHandler.on_pipeline_intent_result(ch, intent, success)
        # Pilot switches to LOITER during Stage 1
        adapter._telemetry.flight_mode = "LOITER"
        adapter._flight_mode_ts = time.monotonic()

    pipeline.on_intent_dispatched = ch.on_pipeline_intent_dispatched
    pipeline.on_intent_result = on_res
    ch.register_handler(CommandAction.TAKEOFF, fm.takeoff)

    pipe_task = asyncio.create_task(pipeline.run_pipeline_loop())
    try:
        msg = ControlMessage(
            sender_id="gs1",
            target_id="drone1",
            timestamp=1.0,
            action=CommandAction.TAKEOFF,
            params={"altitude_m": 2.0},
            cmd_id="cmd-pilot-stage1",
        )
        t0 = time.monotonic()
        ok = await asyncio.wait_for(ch.handle_command(msg), timeout=2.0)
        elapsed = time.monotonic() - t0
        assert ok is False
        assert elapsed < 1.5  # stopped immediately without waiting for 5s deadline
        assert stages[-1][0] == "FAILED"
        assert "Pilot takeover" in (stages[-1][1] or "")
        assert store.is_takeoff_held() is False
        adapter.client.action.land.assert_not_awaited()
    finally:
        pipeline.stop()
        try:
            await asyncio.wait_for(pipe_task, timeout=2.0)
        except asyncio.CancelledError:
            pass


# 6b. Pilot takeover during Stage 2 stops monitor immediately, skips LAND, releases hold
@pytest.mark.asyncio
async def test_pilot_takeover_in_stage2_stops_monitor_and_skips_land():
    cfg = _make_cfg()
    adapter = _make_takeoff_adapter(cfg)
    store = FlightStateStore()
    fm = FlightManager(adapter, store)
    de = SimpleNamespace(evaluate_tick=AsyncMock())
    pipeline = FlightPipeline(store, adapter, cfg, de)
    ch = CommandHandler("drone1", MagicMock(is_failsafe_active=False), adapter, MagicMock(last_heartbeat_time=None))
    ch.takeoff_confirm_timeout_s = 2.0
    ch.takeoff_climb_timeout_s = 5.0
    ch.flight_manager = fm

    stages = []
    ch._send_lifecycle = lambda _s, _a, stage, reason=None, cmd_id=None: stages.append((stage, reason))

    async def on_res(intent, success):
        await CommandHandler.on_pipeline_intent_result(ch, intent, success)
        # Stage 1 passes via IN_AIR, then pilot takes over in STABILIZE during Stage 2
        adapter._telemetry.landed_state = "IN_AIR"
        adapter._landed_state_ts = time.monotonic()
        adapter._telemetry.altitude = 0.6
        adapter._altitude_ts = time.monotonic()
        adapter._telemetry.flight_mode = "STABILIZE"
        adapter._flight_mode_ts = time.monotonic()

    pipeline.on_intent_dispatched = ch.on_pipeline_intent_dispatched
    pipeline.on_intent_result = on_res
    ch.register_handler(CommandAction.TAKEOFF, fm.takeoff)

    pipe_task = asyncio.create_task(pipeline.run_pipeline_loop())
    try:
        msg = ControlMessage(
            sender_id="gs1",
            target_id="drone1",
            timestamp=1.0,
            action=CommandAction.TAKEOFF,
            params={"altitude_m": 2.0},
            cmd_id="cmd-pilot-stage2",
        )
        t0 = time.monotonic()
        ok = await asyncio.wait_for(ch.handle_command(msg), timeout=2.0)
        elapsed = time.monotonic() - t0
        assert ok is False
        assert elapsed < 1.5
        assert stages[-1][0] == "FAILED"
        assert "Pilot takeover" in (stages[-1][1] or "")
        assert store.is_takeoff_held() is False
        adapter.client.action.land.assert_not_awaited()
    finally:
        pipeline.stop()
        try:
            await asyncio.wait_for(pipe_task, timeout=2.0)
        except asyncio.CancelledError:
            pass


# 6c. Stale mode telemetry on timeout skips auto-LAND and warns
@pytest.mark.asyncio
async def test_takeoff_timeout_with_stale_mode_telemetry_skips_land_and_warns():
    cfg = _make_cfg()
    adapter = _make_takeoff_adapter(cfg)
    store = FlightStateStore()
    fm = FlightManager(adapter, store)
    de = SimpleNamespace(evaluate_tick=AsyncMock())
    pipeline = FlightPipeline(store, adapter, cfg, de)
    ch = CommandHandler("drone1", MagicMock(is_failsafe_active=False), adapter, MagicMock(last_heartbeat_time=None))
    ch.takeoff_confirm_timeout_s = 0.2
    ch.takeoff_climb_timeout_s = 0.2
    ch.flight_manager = fm

    stages = []
    ch._send_lifecycle = lambda _s, _a, stage, reason=None, cmd_id=None: stages.append((stage, reason))

    async def on_res(intent, success):
        await CommandHandler.on_pipeline_intent_result(ch, intent, success)
        adapter._flight_mode_ts = time.monotonic() - 10.0  # stale mode telemetry

    pipeline.on_intent_dispatched = ch.on_pipeline_intent_dispatched
    pipeline.on_intent_result = on_res
    ch.register_handler(CommandAction.TAKEOFF, fm.takeoff)

    pipe_task = asyncio.create_task(pipeline.run_pipeline_loop())
    try:
        msg = ControlMessage(
            sender_id="gs1",
            target_id="drone1",
            timestamp=1.0,
            action=CommandAction.TAKEOFF,
            params={"altitude_m": 2.0},
            cmd_id="cmd-stale-mode-timeout",
        )
        ok = await ch.handle_command(msg)
        assert ok is False
        assert stages[-1][0] == "FAILED"
        assert "mode telemetry is stale" in (stages[-1][1] or "")
        assert store.is_takeoff_held() is False
        await asyncio.sleep(0.1)
        adapter.client.action.land.assert_not_awaited()
    finally:
        pipeline.stop()
        try:
            await asyncio.wait_for(pipe_task, timeout=2.0)
        except asyncio.CancelledError:
            pass


# 6d. SAFETY or COLLISION intent takeover skips auto-LAND on timeout
@pytest.mark.asyncio
async def test_takeoff_timeout_with_safety_or_collision_takeover_skips_land():
    cfg = _make_cfg()
    adapter = _make_takeoff_adapter(cfg)
    store = FlightStateStore()
    fm = FlightManager(adapter, store)
    de = SimpleNamespace(evaluate_tick=AsyncMock())
    pipeline = FlightPipeline(store, adapter, cfg, de)
    ch = CommandHandler("drone1", MagicMock(is_failsafe_active=False), adapter, MagicMock(last_heartbeat_time=None))
    ch.takeoff_confirm_timeout_s = 0.25
    ch.takeoff_climb_timeout_s = 0.25
    ch.flight_manager = fm

    stages = []
    ch._send_lifecycle = lambda _s, _a, stage, reason=None, cmd_id=None: stages.append((stage, reason))

    async def on_disp(intent):
        await CommandHandler.on_pipeline_intent_dispatched(ch, intent)
        store.submit_intent(FlightIntent(IntentSource.COLLISION, IntentAction.HOVER, ttl_seconds=10.0))

    pipeline.on_intent_dispatched = on_disp
    pipeline.on_intent_result = ch.on_pipeline_intent_result
    ch.register_handler(CommandAction.TAKEOFF, fm.takeoff)

    pipe_task = asyncio.create_task(pipeline.run_pipeline_loop())
    try:
        msg = ControlMessage(
            sender_id="gs1",
            target_id="drone1",
            timestamp=1.0,
            action=CommandAction.TAKEOFF,
            params={"altitude_m": 2.0},
            cmd_id="cmd-collision-takeover",
        )
        ok = await ch.handle_command(msg)
        assert ok is False
        assert stages[-1][0] == "FAILED"
        assert "SAFETY/COLLISION active" in (stages[-1][1] or "")
        assert store.is_takeoff_held() is False
        await asyncio.sleep(0.1)
        adapter.client.action.land.assert_not_awaited()
    finally:
        pipeline.stop()
        try:
            await asyncio.wait_for(pipe_task, timeout=2.0)
        except asyncio.CancelledError:
            pass
