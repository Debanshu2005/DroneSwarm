import asyncio
import time
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock
import pytest

from DroneOS.shared.config.models import FlightConfig
from DroneOS.shared.protocol.messages import CommandAction, ControlMessage
from DroneOS.adapters.px4_adapter import PX4FlightController
from DroneOS.core.flight_manager import FlightManager
from DroneOS.core.flight_state import FlightStateStore
from DroneOS.core.flight_pipeline import FlightPipeline
from DroneOS.core.command_handler import CommandHandler


def _make_cfg(**overrides):
    kwargs = dict(
        adapter_type="px4",
        px4_connection_string="udp://:14540",
        airsim_host="127.0.0.1",
        airsim_port=41451,
        vehicle_name="Drone1",
        takeoff_altitude=2.5,
        max_velocity=5.0,
        pipeline_hz=20.0,
    )
    kwargs.update(overrides)
    return FlightConfig(**kwargs)


@pytest.mark.asyncio
async def test_takeoff_propagates_denied_offboard_stop_without_calling_takeoff():
    adapter = PX4FlightController("drone1", _make_cfg())
    adapter._connected = True
    adapter._offboard_active = True
    adapter._armed_ts = time.monotonic()
    adapter._flight_mode_ts = time.monotonic()
    adapter._altitude_ts = time.monotonic()
    adapter._gps_fix_type = "FIX_3D"
    adapter._gps_info_ts = time.monotonic()
    adapter._telemetry.gps_valid = True
    adapter._telemetry.armed_state = "ARMED"
    adapter._telemetry.flight_mode = "GUIDED"

    takeoff_mock = AsyncMock()

    async def denied_stop():
        raise RuntimeError("COMMAND_DENIED")

    adapter.client = SimpleNamespace(
        offboard=SimpleNamespace(stop=denied_stop),
        action=SimpleNamespace(set_takeoff_altitude=AsyncMock(), takeoff=takeoff_mock),
    )

    with pytest.raises(RuntimeError, match="Failed to stop Offboard setpoint stream"):
        await adapter.takeoff(2.0)

    takeoff_mock.assert_not_awaited()


@pytest.mark.asyncio
async def test_takeoff_propagates_altitude_setup_failure_without_calling_takeoff():
    adapter = PX4FlightController("drone1", _make_cfg())
    adapter._connected = True
    adapter._armed_ts = time.monotonic()
    adapter._flight_mode_ts = time.monotonic()
    adapter._altitude_ts = time.monotonic()
    adapter._gps_fix_type = "FIX_3D"
    adapter._gps_info_ts = time.monotonic()
    adapter._telemetry.gps_valid = True
    adapter._telemetry.armed_state = "ARMED"
    adapter._telemetry.flight_mode = "GUIDED"

    takeoff_mock = AsyncMock()

    async def fail_alt(_alt):
        raise RuntimeError("ActionError: FAILED")

    adapter.client = SimpleNamespace(
        offboard=SimpleNamespace(stop=AsyncMock()),
        action=SimpleNamespace(set_takeoff_altitude=fail_alt, takeoff=takeoff_mock),
    )

    with pytest.raises(RuntimeError, match="ActionError: FAILED"):
        await adapter.takeoff(2.0)

    takeoff_mock.assert_not_awaited()


@pytest.mark.asyncio
async def test_stale_armed_state_rejected_after_arm_timeout(monkeypatch):
    adapter = PX4FlightController("drone1", _make_cfg())
    adapter._connected = True
    adapter._telemetry.armed_state = "ARMED"
    adapter._armed_ts = time.monotonic() - 10.0  # stale!

    async def fast_sleep(_dt):
        return None

    import DroneOS.adapters.px4_adapter as px4_mod
    monkeypatch.setattr(px4_mod.asyncio, "sleep", fast_sleep)

    async def timeout_fn():
        raise RuntimeError("TIMEOUT: 'Timeout'")

    adapter.client = SimpleNamespace(action=SimpleNamespace(arm=timeout_fn))

    with pytest.raises(RuntimeError, match="did not arm"):
        await adapter.arm()


@pytest.mark.asyncio
async def test_acknowledged_takeoff_with_no_climb_fails_in_real_pipeline():
    cfg = _make_cfg()
    adapter = PX4FlightController("drone1", cfg)
    adapter._connected = True
    adapter._armed_ts = time.monotonic()
    adapter._flight_mode_ts = time.monotonic()
    adapter._altitude_ts = time.monotonic()
    adapter._gps_fix_type = "FIX_3D"
    adapter._gps_info_ts = time.monotonic()
    adapter._telemetry.gps_valid = True
    adapter._telemetry.armed_state = "ARMED"
    adapter._telemetry.flight_mode = "GUIDED"
    adapter._telemetry.altitude = 0.0
    adapter._telemetry.landed_state = "ON_GROUND"
    adapter.client = SimpleNamespace(
        offboard=SimpleNamespace(stop=AsyncMock()),
        action=SimpleNamespace(set_takeoff_altitude=AsyncMock(), takeoff=AsyncMock()),
    )

    store = FlightStateStore()
    fm = FlightManager(adapter, store)
    de = SimpleNamespace(evaluate_tick=AsyncMock())
    pipeline = FlightPipeline(store, adapter, cfg, de)
    ch = CommandHandler("drone1", MagicMock(is_failsafe_active=False), adapter, MagicMock(last_heartbeat_time=None))
    ch.takeoff_confirm_timeout_s = 0.25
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
            cmd_id="cmd-no-climb",
        )
        ok = await ch.handle_command(msg)
        assert ok is False
        stage_names = [s for s, _ in stages]
        assert "FC_ACKNOWLEDGED" in stage_names
        assert stage_names[-1] == "FAILED"
        assert any("no liftoff" in (r or "") for s, r in stages if s == "FAILED")
    finally:
        pipeline.stop()
        try:
            await asyncio.wait_for(pipe_task, timeout=2.0)
        except asyncio.CancelledError:
            pass
@pytest.mark.asyncio
async def test_real_pipeline_land_preempts_blocked_takeoff_and_ignores_late_result():
    cfg = _make_cfg()
    store = FlightStateStore()

    takeoff_entered = asyncio.Event()
    takeoff_release = asyncio.Event()
    land_started = asyncio.Event()
    call_order = []

    fc = MagicMock()
    fc.config = cfg
    fc.requires_async_takeoff_confirm = False
    fc._telemetry = MagicMock(altitude=5.0)

    async def blocked_takeoff(_alt):
        call_order.append("takeoff_start")
        takeoff_entered.set()
        try:
            await takeoff_release.wait()
        except asyncio.CancelledError:
            call_order.append("takeoff_cancelled")
            raise
        call_order.append("takeoff_end")
        return True

    async def fast_land():
        call_order.append("land_start")
        land_started.set()
        return True

    fc.takeoff = blocked_takeoff
    fc.land = fast_land
    fc.get_telemetry = AsyncMock(return_value=SimpleNamespace(
        timestamp=time.time(),
        armed_state="ARMED",
        altitude=5.0,
        flight_mode="GUIDED",
        gps_valid=True,
        home_valid=True,
        local_pos_valid=True,
        landed_state="IN_AIR",
    ))

    fm = FlightManager(fc, store)
    de = SimpleNamespace(evaluate_tick=AsyncMock())
    pipeline = FlightPipeline(store, fc, cfg, de)
    ch = CommandHandler("drone1", MagicMock(is_failsafe_active=False), fc, MagicMock(last_heartbeat_time=None))
    ch.flight_manager = fm

    stages = []
    ch._send_lifecycle = lambda _s, action, stage, reason=None, cmd_id=None: stages.append((action, stage, reason))

    pipeline.on_intent_dispatched = ch.on_pipeline_intent_dispatched
    pipeline.on_intent_result = ch.on_pipeline_intent_result
    ch.register_handler(CommandAction.TAKEOFF, fm.takeoff)
    ch.register_handler(CommandAction.LAND, fm.land)

    pipe_task = asyncio.create_task(pipeline.run_pipeline_loop())
    try:
        takeoff_msg = ControlMessage(
            sender_id="gs1",
            target_id="drone1",
            timestamp=1.0,
            action=CommandAction.TAKEOFF,
            params={"altitude_m": 2.0},
            cmd_id="cmd-takeoff",
        )
        land_msg = ControlMessage(
            sender_id="gs1",
            target_id="drone1",
            timestamp=2.0,
            action=CommandAction.LAND,
            params={},
            cmd_id="cmd-land",
        )

        t_task = asyncio.create_task(ch.handle_command(takeoff_msg))
        await asyncio.wait_for(takeoff_entered.wait(), timeout=2.0)

        # Send LAND while takeoff() is still blocked inside the adapter
        l_task = asyncio.create_task(ch.handle_command(land_msg))
        await asyncio.wait_for(land_started.wait(), timeout=2.0)

        # Crucial assertion: LAND reached the adapter BEFORE takeoff_release was set!
        assert not takeoff_release.is_set()
        assert "land_start" in call_order
        assert call_order.index("land_start") > call_order.index("takeoff_start")

        # Release any remaining takeoff state and verify clean outcomes
        takeoff_release.set()
        assert await asyncio.wait_for(l_task, timeout=2.0) is True
        assert await asyncio.wait_for(t_task, timeout=2.0) is False
        assert ch._active_critical_command is None
        assert (CommandAction.LAND, "ACCEPTED", None) in stages
    finally:
        takeoff_release.set()
        pipeline.stop()
        await asyncio.wait_for(pipe_task, timeout=2.0)


@pytest.mark.asyncio
async def test_taking_off_at_zero_climb_does_not_confirm_liftoff():
    cfg = _make_cfg()
    adapter = PX4FlightController("drone1", cfg)
    adapter._connected = True
    adapter._armed_ts = time.monotonic()
    adapter._flight_mode_ts = time.monotonic()
    adapter._altitude_ts = time.monotonic()
    adapter._altitude_ts = time.monotonic()
    adapter._landed_state_ts = time.monotonic()
    adapter._gps_fix_type = "FIX_3D"
    adapter._gps_info_ts = time.monotonic()
    adapter._telemetry.gps_valid = True
    adapter._telemetry.armed_state = "ARMED"
    adapter._telemetry.flight_mode = "GUIDED"
    adapter._telemetry.altitude = 0.0
    adapter._telemetry.landed_state = "ON_GROUND"
    adapter.client = SimpleNamespace(
        offboard=SimpleNamespace(is_active=AsyncMock(return_value=False), stop=AsyncMock()),
        action=SimpleNamespace(set_takeoff_altitude=AsyncMock(), takeoff=AsyncMock()),
    )

    store = FlightStateStore()
    fm = FlightManager(adapter, store)
    de = SimpleNamespace(evaluate_tick=AsyncMock())
    pipeline = FlightPipeline(store, adapter, cfg, de)
    ch = CommandHandler("drone1", MagicMock(is_failsafe_active=False), adapter, MagicMock(last_heartbeat_time=None))
    ch.takeoff_confirm_timeout_s = 0.25
    ch.flight_manager = fm

    stages = []
    ch._send_lifecycle = lambda _s, _a, stage, reason=None, cmd_id=None: stages.append((stage, reason))

    async def on_disp(intent):
        await CommandHandler.on_pipeline_intent_dispatched(ch, intent)
        adapter._telemetry.landed_state = "TAKING_OFF"
        adapter._landed_state_ts = time.monotonic()
        adapter._telemetry.altitude = 0.0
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
            cmd_id="cmd-taking-off-zero-climb",
        )
        ok = await ch.handle_command(msg)
        assert ok is False
        assert stages[-1][0] == "FAILED"
        assert not store.is_takeoff_held()
    finally:
        pipeline.stop()
        try:
            await asyncio.wait_for(pipe_task, timeout=2.0)
        except asyncio.CancelledError:
            pass
@pytest.mark.asyncio
async def test_stale_in_air_does_not_confirm_liftoff():
    cfg = _make_cfg()
    adapter = PX4FlightController("drone1", cfg)
    adapter._connected = True
    adapter._armed_ts = time.monotonic()
    adapter._flight_mode_ts = time.monotonic()
    adapter._altitude_ts = time.monotonic()
    adapter._altitude_ts = time.monotonic()
    # Pre-dispatch IN_AIR timestamp (must NOT satisfy post-dispatch liftoff)
    adapter._landed_state_ts = time.monotonic() - 1.0
    adapter._telemetry.gps_valid = True
    adapter._telemetry.armed_state = "ARMED"
    adapter._telemetry.flight_mode = "GUIDED"
    adapter._telemetry.altitude = 0.0
    adapter._telemetry.landed_state = "IN_AIR"
    adapter.client = SimpleNamespace(
        offboard=SimpleNamespace(is_active=AsyncMock(return_value=False), stop=AsyncMock()),
        action=SimpleNamespace(set_takeoff_altitude=AsyncMock(), takeoff=AsyncMock()),
    )

    store = FlightStateStore()
    fm = FlightManager(adapter, store)
    de = SimpleNamespace(evaluate_tick=AsyncMock())
    pipeline = FlightPipeline(store, adapter, cfg, de)
    ch = CommandHandler("drone1", MagicMock(is_failsafe_active=False), adapter, MagicMock(last_heartbeat_time=None))
    ch.takeoff_confirm_timeout_s = 0.25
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
            cmd_id="cmd-stale-in-air",
        )
        ok = await ch.handle_command(msg)
        assert ok is False
        assert stages[-1][0] == "FAILED"
    finally:
        pipeline.stop()
        try:
            await asyncio.wait_for(pipe_task, timeout=2.0)
        except asyncio.CancelledError:
            pass
@pytest.mark.asyncio
async def test_missing_altitude_baseline_never_uses_zero():
    cfg = _make_cfg()
    adapter = PX4FlightController("drone1", cfg)
    adapter._connected = True
    adapter._armed_ts = time.monotonic()
    adapter._flight_mode_ts = time.monotonic()
    adapter._altitude_ts = time.monotonic()
    # Missing pre-dispatch altitude baseline (_altitude_ts == 0.0, altitude is None)
    adapter._altitude_ts = 0.0
    adapter._landed_state_ts = 0.0
    adapter._gps_fix_type = "FIX_3D"
    adapter._gps_info_ts = time.monotonic()
    adapter._telemetry.gps_valid = True
    adapter._telemetry.armed_state = "ARMED"
    adapter._telemetry.flight_mode = "GUIDED"
    adapter._telemetry.altitude = None
    adapter._telemetry.landed_state = "ON_GROUND"
    adapter.client = SimpleNamespace(
        offboard=SimpleNamespace(is_active=AsyncMock(return_value=False), stop=AsyncMock()),
        action=SimpleNamespace(set_takeoff_altitude=AsyncMock(), takeoff=AsyncMock()),
    )

    store = FlightStateStore()
    fm = FlightManager(adapter, store)
    de = SimpleNamespace(evaluate_tick=AsyncMock())
    pipeline = FlightPipeline(store, adapter, cfg, de)
    ch = CommandHandler("drone1", MagicMock(is_failsafe_active=False), adapter, MagicMock(last_heartbeat_time=None))
    ch.takeoff_confirm_timeout_s = 0.25
    ch.flight_manager = fm

    stages = []
    ch._send_lifecycle = lambda _s, _a, stage, reason=None, cmd_id=None: stages.append((stage, reason))

    async def on_disp(intent):
        await CommandHandler.on_pipeline_intent_dispatched(ch, intent)
        # Even if a post-dispatch altitude of 1.0m arrives, without a valid baseline
        # (and without fresh IN_AIR), it must NOT fabricate a 0.0m baseline.
        adapter._telemetry.altitude = 1.0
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
            cmd_id="cmd-no-baseline",
        )
        ok = await ch.handle_command(msg)
        assert ok is False
        assert stages[-1][0] == "FAILED"
        assert "valid altitude baseline" in (stages[-1][1] or "")
    finally:
        pipeline.stop()
        try:
            await asyncio.wait_for(pipe_task, timeout=2.0)
        except asyncio.CancelledError:
            pass
@pytest.mark.asyncio
async def test_failed_offboard_probe_requires_stop_before_takeoff():
    adapter = PX4FlightController("drone1", _make_cfg())
    adapter._connected = True
    adapter._offboard_active = False
    adapter._armed_ts = time.monotonic()
    adapter._flight_mode_ts = time.monotonic()
    adapter._altitude_ts = time.monotonic()
    adapter._gps_fix_type = "FIX_3D"
    adapter._gps_info_ts = time.monotonic()
    adapter._telemetry.gps_valid = True
    adapter._telemetry.armed_state = "ARMED"
    adapter._telemetry.flight_mode = "GUIDED"

    takeoff_mock = AsyncMock()
    stop_mock = AsyncMock(side_effect=RuntimeError("STOP_FAILED"))

    async def broken_probe():
        raise RuntimeError("PROBE_FAILED")

    adapter.client = SimpleNamespace(
        offboard=SimpleNamespace(is_active=broken_probe, stop=stop_mock),
        action=SimpleNamespace(set_takeoff_altitude=AsyncMock(), takeoff=takeoff_mock),
    )

    with pytest.raises(RuntimeError, match="Failed to stop Offboard setpoint stream"):
        await adapter.takeoff(2.0)

    stop_mock.assert_awaited_once()
    takeoff_mock.assert_not_awaited()


@pytest.mark.asyncio
async def test_guided_mode_entry_uses_mavlink_direct_without_offboard_stream(monkeypatch):
    adapter = PX4FlightController("drone1", _make_cfg())
    adapter._connected = True
    adapter._autopilot_type = "ARDUPILOT"
    adapter._fc_vehicle_type = 2
    adapter._fc_custom_mode = 5
    adapter._fc_heartbeat_ts = time.monotonic()
    adapter._telemetry.flight_mode = "LOITER"
    adapter._flight_mode_ts = time.monotonic()
    adapter._fc_target_system = 1
    adapter._fc_target_component = 1

    sent_messages = []

    async def fake_send_message(msg):
        sent_messages.append(msg)
        adapter._telemetry.flight_mode = "GUIDED"
        adapter._flight_mode_ts = time.monotonic()
        adapter._fc_custom_mode = 4
        adapter._fc_heartbeat_ts = time.monotonic()

    offboard_start_mock = AsyncMock()
    offboard_set_vel_mock = AsyncMock()

    async def fast_sleep(_dt):
        return None

    import DroneOS.adapters.px4_adapter as px4_mod
    monkeypatch.setattr(px4_mod.asyncio, "sleep", fast_sleep)

    adapter.client = SimpleNamespace(
        offboard=SimpleNamespace(
            is_active=AsyncMock(return_value=False),
            stop=AsyncMock(),
            start=offboard_start_mock,
            set_velocity_body=offboard_set_vel_mock,
        ),
        mavlink_direct=SimpleNamespace(send_message=fake_send_message),
    )

    assert await adapter.set_mode("GUIDED") is True
    assert len(sent_messages) == 1
    assert sent_messages[0].message_name == "COMMAND_LONG"
    offboard_start_mock.assert_not_awaited()
    offboard_set_vel_mock.assert_not_awaited()
    assert adapter._mode_keepalive_task is None


@pytest.mark.asyncio
async def test_arm_timeout_with_zero_timestamp_rejects(monkeypatch):
    adapter = PX4FlightController("drone1", _make_cfg())
    adapter._connected = True
    adapter._telemetry.armed_state = "ARMED"
    adapter._armed_ts = 0.0  # never observed in current session

    async def fast_sleep(_dt):
        return None

    import DroneOS.adapters.px4_adapter as px4_mod
    monkeypatch.setattr(px4_mod.asyncio, "sleep", fast_sleep)

    async def timeout_fn():
        raise RuntimeError("TIMEOUT: 'Timeout'")

    adapter.client = SimpleNamespace(action=SimpleNamespace(arm=timeout_fn))

    with pytest.raises(RuntimeError, match="without fresh ARMED telemetry"):
        await adapter.arm()


@pytest.mark.asyncio
async def test_queued_mission_and_formation_held_during_liftoff_monitoring():
    from DroneOS.core.intents import FlightIntent, IntentSource, IntentAction

    cfg = _make_cfg()
    adapter = PX4FlightController("drone1", cfg)
    adapter._connected = True
    adapter._armed_ts = time.monotonic()
    adapter._flight_mode_ts = time.monotonic()
    adapter._altitude_ts = time.monotonic()
    adapter._altitude_ts = time.monotonic()
    adapter._landed_state_ts = time.monotonic()
    adapter._gps_fix_type = "FIX_3D"
    adapter._gps_info_ts = time.monotonic()
    adapter._telemetry.gps_valid = True
    adapter._telemetry.armed_state = "ARMED"
    adapter._telemetry.flight_mode = "GUIDED"
    adapter._telemetry.altitude = 0.0
    adapter._telemetry.landed_state = "ON_GROUND"

    goto_mock = AsyncMock(return_value=True)
    adapter.goto_location = goto_mock
    adapter.client = SimpleNamespace(
        offboard=SimpleNamespace(is_active=AsyncMock(return_value=False), stop=AsyncMock()),
        action=SimpleNamespace(set_takeoff_altitude=AsyncMock(), takeoff=AsyncMock()),
    )

    store = FlightStateStore()
    fm = FlightManager(adapter, store)
    de = SimpleNamespace(evaluate_tick=AsyncMock())
    pipeline = FlightPipeline(store, adapter, cfg, de)
    ch = CommandHandler("drone1", MagicMock(is_failsafe_active=False), adapter, MagicMock(last_heartbeat_time=None))
    ch.takeoff_confirm_timeout_s = 2.0
    ch.flight_manager = fm

    dispatched_event = asyncio.Event()
    orig_dispatched = ch.on_pipeline_intent_dispatched

    async def on_disp(intent):
        await orig_dispatched(intent)
        dispatched_event.set()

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
            cmd_id="cmd-hold-check",
        )
        t_task = asyncio.create_task(ch.handle_command(msg))
        await asyncio.wait_for(dispatched_event.wait(), timeout=2.0)

        # Submit FORMATION and MISSION intents while liftoff monitoring is active
        store.submit_intent(FlightIntent(IntentSource.FORMATION, IntentAction.GOTO, ttl_seconds=5.0, params={"lat": 1.0, "lon": 2.0, "alt": 3.0}))
        store.submit_intent(FlightIntent(IntentSource.MISSION, IntentAction.GOTO, ttl_seconds=5.0, params={"lat": 4.0, "lon": 5.0, "alt": 6.0}))
        await asyncio.sleep(0.15)
        assert store.is_takeoff_held() is True
        goto_mock.assert_not_awaited()

        # IN_AIR alone must NOT release takeoff_hold; altitude must reach 90% of target (1.8m)
        adapter._telemetry.landed_state = "IN_AIR"
        adapter._landed_state_ts = time.monotonic()
        await asyncio.sleep(0.15)
        assert store.is_takeoff_held() is True
        goto_mock.assert_not_awaited()

        # Now deliver relative altitude >= 90% of target (1.85m >= 1.80m) -> hold releases
        adapter._telemetry.altitude = 1.85
        adapter._altitude_ts = time.monotonic()
        assert await asyncio.wait_for(t_task, timeout=2.0) is True
        assert store.is_takeoff_held() is False

        # Pipeline should now execute the queued FORMATION intent
        await asyncio.sleep(0.15)
        goto_mock.assert_awaited()
    finally:
        pipeline.stop()
        try:
            await asyncio.wait_for(pipe_task, timeout=2.0)
        except asyncio.CancelledError:
            pass


@pytest.mark.asyncio
async def test_guided_entry_confirms_with_real_flight_mode_offboard_enum_without_offboard_stream(monkeypatch):
    from mavsdk.telemetry import FlightMode

    adapter = PX4FlightController("drone1", _make_cfg())
    adapter._connected = True
    adapter._autopilot_type = "ARDUPILOT"
    adapter._fc_vehicle_type = 2
    adapter._fc_custom_mode = 5
    adapter._fc_heartbeat_ts = time.monotonic()
    adapter._fc_target_system = 1
    adapter._fc_target_component = 1
    adapter._telemetry.flight_mode = FlightMode.HOLD.name
    adapter._flight_mode_ts = time.monotonic()

    sent_messages = []

    async def fake_send_message(msg):
        sent_messages.append(msg)
        # Drive BOTH generic FlightMode.OFFBOARD telemetry and bound ArduCopter HEARTBEAT (custom_mode=4)
        adapter._telemetry.flight_mode = getattr(FlightMode.OFFBOARD, "name", str(FlightMode.OFFBOARD))
        adapter._flight_mode_ts = time.monotonic()
        adapter._fc_custom_mode = 4
        adapter._fc_heartbeat_ts = time.monotonic()

    offboard_start_mock = AsyncMock()
    offboard_set_vel_mock = AsyncMock()

    async def fast_sleep(_dt):
        return None

    import DroneOS.adapters.px4_adapter as px4_mod
    monkeypatch.setattr(px4_mod.asyncio, "sleep", fast_sleep)

    adapter.client = SimpleNamespace(
        offboard=SimpleNamespace(
            is_active=AsyncMock(return_value=False),
            stop=AsyncMock(),
            start=offboard_start_mock,
            set_velocity_body=offboard_set_vel_mock,
        ),
        mavlink_direct=SimpleNamespace(send_message=fake_send_message),
    )

    assert await adapter.set_mode("GUIDED") is True
    assert len(sent_messages) == 1
    offboard_start_mock.assert_not_awaited()
    offboard_set_vel_mock.assert_not_awaited()
    assert adapter._mode_keepalive_task is None


@pytest.mark.asyncio
async def test_guided_entry_rejects_stale_mode_telemetry(monkeypatch):
    from mavsdk.telemetry import FlightMode

    adapter = PX4FlightController("drone1", _make_cfg())
    adapter._connected = True
    adapter._autopilot_type = "ARDUPILOT"
    adapter._fc_vehicle_type = 2
    adapter._fc_custom_mode = 5
    adapter._fc_heartbeat_ts = time.monotonic()
    adapter._fc_target_system = 1
    adapter._fc_target_component = 1
    # Pre-request mode is NOT GUIDED/OFFBOARD; after request, stale heartbeat must not confirm
    adapter._telemetry.flight_mode = FlightMode.HOLD.name
    stale_ts = time.monotonic() - 0.1
    adapter._flight_mode_ts = stale_ts

    async def fake_send_message(_msg):
        # Change generic flight_mode without updating bound FC heartbeat custom_mode/timestamp
        adapter._telemetry.flight_mode = FlightMode.OFFBOARD.name
        adapter._flight_mode_ts = time.monotonic()

    async def fast_sleep(_dt):
        return None

    import DroneOS.adapters.px4_adapter as px4_mod
    monkeypatch.setattr(px4_mod.asyncio, "sleep", fast_sleep)

    adapter.client = SimpleNamespace(
        offboard=SimpleNamespace(is_active=AsyncMock(return_value=False), stop=AsyncMock()),
        mavlink_direct=SimpleNamespace(send_message=fake_send_message),
    )

    with pytest.raises(RuntimeError, match="not confirmed"):
        await adapter.set_mode("GUIDED")


@pytest.mark.asyncio
async def test_missing_mavlink_direct_leaves_core_adapter_available(monkeypatch):
    import DroneOS.adapters.px4_adapter as px4_mod

    monkeypatch.setattr(px4_mod, "MavlinkMessage", None)
    assert px4_mod.System is not None

    adapter = PX4FlightController("drone1", _make_cfg())
    adapter._connected = True
    adapter._autopilot_type = "ARDUPILOT"
    adapter._fc_vehicle_type = 2
    adapter._fc_custom_mode = 5
    adapter._fc_heartbeat_ts = time.monotonic()
    adapter._fc_target_system = 1
    adapter._fc_target_component = 1
    adapter._telemetry.flight_mode = "HOLD"
    adapter._flight_mode_ts = time.monotonic()
    adapter.client = SimpleNamespace(
        offboard=SimpleNamespace(is_active=AsyncMock(return_value=False), stop=AsyncMock()),
        action=SimpleNamespace(arm=AsyncMock()),
    )

    # Core action still works without MavlinkDirect
    assert await adapter.arm() is True
    # Mode-only GUIDED reports unavailability clearly
    with pytest.raises(RuntimeError, match="GUIDED mode-only switch is unavailable"):
        await adapter.set_mode("GUIDED")


@pytest.mark.asyncio
async def test_guided_entry_targets_non_default_fc_system_id(monkeypatch):
    from mavsdk.telemetry import FlightMode

    cfg = _make_cfg(mavsdk_sysid=241, mavsdk_compid=191)
    adapter = PX4FlightController("drone1", cfg)
    adapter._connected = True
    adapter._autopilot_type = "ARDUPILOT"
    adapter._telemetry.flight_mode = "HOLD"
    adapter._flight_mode_ts = time.monotonic()

    # Unknown target must fail clearly before sending
    adapter.client = SimpleNamespace(
        offboard=SimpleNamespace(is_active=AsyncMock(return_value=False), stop=AsyncMock()),
        mavlink_direct=SimpleNamespace(send_message=AsyncMock()),
    )
    with pytest.raises(RuntimeError, match="target autopilot MAVLink system/component ID is unknown"):
        await adapter.set_mode("GUIDED")

    # Discover non-default FC system/component ID (42/1) and autopilot=3 (ARDUPILOT)
    adapter._fc_target_system = 42
    adapter._fc_target_component = 1
    adapter._autopilot_type = "ARDUPILOT"
    adapter._fc_vehicle_type = 2
    adapter._fc_custom_mode = 5
    adapter._fc_heartbeat_ts = time.monotonic()

    sent_messages = []

    async def fake_send_message(msg):
        sent_messages.append(msg)
        adapter._telemetry.flight_mode = FlightMode.OFFBOARD.name
        adapter._flight_mode_ts = time.monotonic()
        adapter._fc_custom_mode = 4
        adapter._fc_heartbeat_ts = time.monotonic()

    async def fast_sleep(_dt):
        return None

    import DroneOS.adapters.px4_adapter as px4_mod
    monkeypatch.setattr(px4_mod.asyncio, "sleep", fast_sleep)

    adapter.client = SimpleNamespace(
        _sysid=241,
        _compid=191,
        offboard=SimpleNamespace(is_active=AsyncMock(return_value=False), stop=AsyncMock()),
        mavlink_direct=SimpleNamespace(send_message=fake_send_message),
    )

    assert await adapter.set_mode("GUIDED") is True
    assert len(sent_messages) == 1
    assert sent_messages[0].system_id == 241
    assert sent_messages[0].component_id == 191
    assert sent_messages[0].target_system_id == 42
    assert sent_messages[0].target_component_id == 1


@pytest.mark.asyncio
async def test_configured_fc_system_17_ignores_system_41_heartbeat(monkeypatch):
    import json

    cfg = _make_cfg(mavlink_target_system=17, mavlink_target_component=1)
    adapter = PX4FlightController("drone1", cfg)
    adapter._connected = True
    adapter._telemetry.flight_mode = "HOLD"
    adapter._flight_mode_ts = time.monotonic()

    sent_messages = []

    async def hb_stream(_name):
        # First: heartbeat from configured target 17 (ArduCopter, LOITER=5)
        yield SimpleNamespace(
            system_id=17,
            component_id=1,
            fields_json=json.dumps({"type": 2, "autopilot": 3, "custom_mode": 5}),
        )
        # Second: unrelated heartbeat from system 41 (PX4, custom_mode=4) must be ignored
        yield SimpleNamespace(
            system_id=41,
            component_id=1,
            fields_json=json.dumps({"type": 2, "autopilot": 12, "custom_mode": 4}),
        )
        adapter._connected = False

    async def fake_send_message(msg):
        sent_messages.append(msg)
        # Unrelated system 41 heartbeat with custom_mode=4 must NOT confirm GUIDED
        adapter._fc_heartbeat_ts = time.monotonic()
        # Drive heartbeat subscription with 41 then 17
        async def post_send_hb(_name):
            yield SimpleNamespace(
                system_id=41,
                component_id=1,
                fields_json=json.dumps({"type": 2, "autopilot": 3, "custom_mode": 4}),
            )
            # Only system 17 reporting custom_mode=4 (GUIDED) should confirm
            yield SimpleNamespace(
                system_id=17,
                component_id=1,
                fields_json=json.dumps({"type": 2, "autopilot": 3, "custom_mode": 4}),
            )
            adapter._connected = False

        adapter.client.mavlink_direct.message = post_send_hb
        await adapter._subscribe_heartbeat()
        adapter._connected = True

    async def fast_sleep(_dt):
        return None

    import DroneOS.adapters.px4_adapter as px4_mod
    monkeypatch.setattr(px4_mod.asyncio, "sleep", fast_sleep)

    adapter.client = SimpleNamespace(
        offboard=SimpleNamespace(is_active=AsyncMock(return_value=False), stop=AsyncMock()),
        mavlink_direct=SimpleNamespace(message=hb_stream, send_message=fake_send_message),
    )

    await adapter._subscribe_heartbeat()
    adapter._connected = True
    assert adapter._fc_target_system == 17
    assert adapter._autopilot_type == "ARDUPILOT"
    assert adapter._fc_custom_mode == 5

    assert await adapter.set_mode("GUIDED") is True
    assert len(sent_messages) == 1
    assert sent_messages[0].target_system_id == 17
    assert sent_messages[0].target_component_id == 1
    assert adapter._fc_custom_mode == 4


@pytest.mark.asyncio
async def test_auto_discovered_fc_followed_by_conflicting_heartbeat_fails_safely():
    import json

    adapter = PX4FlightController("drone1", _make_cfg())
    adapter._connected = True

    async def hb_stream(_name):
        # First: auto-discovered ArduCopter system 12
        yield SimpleNamespace(
            system_id=12,
            component_id=1,
            fields_json=json.dumps({"type": 2, "autopilot": 3, "custom_mode": 5}),
        )
        # Second: conflicting autopilot system 41
        yield SimpleNamespace(
            system_id=41,
            component_id=1,
            fields_json=json.dumps({"type": 2, "autopilot": 3, "custom_mode": 4}),
        )
        adapter._connected = False

    send_mock = AsyncMock()
    adapter.client = SimpleNamespace(
        offboard=SimpleNamespace(is_active=AsyncMock(return_value=False), stop=AsyncMock()),
        mavlink_direct=SimpleNamespace(message=hb_stream, send_message=send_mock),
    )

    await adapter._subscribe_heartbeat()
    adapter._connected = True

    # Bound identity must NOT be overwritten by system 41
    assert adapter._fc_target_system == 12
    assert adapter._fc_custom_mode == 5
    assert adapter._fc_identity_ambiguous is True

    with pytest.raises(RuntimeError, match="multiple autopilot heartbeats observed"):
        await adapter.set_mode("GUIDED")
    send_mock.assert_not_awaited()


@pytest.mark.asyncio
async def test_guided_rejects_px4_and_unknown_firmware_before_sending(monkeypatch):
    import json

    adapter = PX4FlightController("drone1", _make_cfg(mavlink_target_system=1, mavlink_target_component=1))
    adapter._connected = True
    send_mock = AsyncMock()
    offboard_start_mock = AsyncMock()

    async def px4_hb(_name):
        yield SimpleNamespace(
            system_id=1,
            component_id=1,
            fields_json=json.dumps({"type": 2, "autopilot": 12, "custom_mode": 0}),
        )
        adapter._connected = False

    adapter.client = SimpleNamespace(
        offboard=SimpleNamespace(
            is_active=AsyncMock(return_value=False),
            stop=AsyncMock(),
            start=offboard_start_mock,
            set_velocity_body=AsyncMock(),
        ),
        mavlink_direct=SimpleNamespace(message=px4_hb, send_message=send_mock),
    )

    # Missing/unknown target heartbeat must reject GUIDED before sending
    with pytest.raises(RuntimeError, match="HEARTBEAT is missing or stale"):
        await adapter.set_mode("GUIDED")
    send_mock.assert_not_awaited()

    # Known PX4 firmware must reject GUIDED before sending
    await adapter._subscribe_heartbeat()
    adapter._connected = True
    assert adapter._autopilot_type == "PX4"
    with pytest.raises(RuntimeError, match="cannot be sent to a PX4 autopilot"):
        await adapter.set_mode("GUIDED")
    send_mock.assert_not_awaited()

    # PX4 OFFBOARD behavior remains preserved
    async def fast_sleep(_dt):
        return None

    import DroneOS.adapters.px4_adapter as px4_mod
    monkeypatch.setattr(px4_mod.asyncio, "sleep", fast_sleep)

    async def fake_offboard_start():
        adapter._telemetry.flight_mode = "OFFBOARD"
        adapter._flight_mode_ts = time.monotonic()

    adapter.client.offboard.start = fake_offboard_start
    try:
        assert await adapter.set_mode("OFFBOARD") is True
    finally:
        adapter._connected = False
        adapter._stop_mode_keepalive()


@pytest.mark.asyncio
async def test_reconnect_clears_target_identity_and_mode_confirmation_state(monkeypatch):
    adapter = PX4FlightController("drone1", _make_cfg())
    adapter._fc_target_system = 17
    adapter._fc_target_component = 1
    adapter._autopilot_type = "ARDUPILOT"
    adapter._fc_custom_mode = 4
    adapter._fc_heartbeat_ts = time.monotonic()
    adapter._fc_identity_ambiguous = True
    adapter._flight_mode_ts = time.monotonic()
    adapter._telemetry.flight_mode = "OFFBOARD"

    import DroneOS.adapters.px4_adapter as px4_mod
    monkeypatch.setattr(px4_mod, "System", None)

    assert await adapter.connect() is False
    assert adapter._fc_target_system is None
    assert adapter._fc_target_component is None
    assert adapter._autopilot_type is None
    assert adapter._fc_custom_mode is None
    assert adapter._fc_heartbeat_ts == 0.0
    assert adapter._fc_identity_ambiguous is False
    assert adapter._flight_mode_ts == 0.0
    assert adapter._telemetry.flight_mode == "disconnected"


@pytest.mark.asyncio
async def test_guided_stays_unconfirmed_on_generic_offboard_while_target_17_unchanged(monkeypatch):
    from mavsdk.telemetry import FlightMode

    cfg = _make_cfg(mavlink_target_system=17, mavlink_target_component=1)
    adapter = PX4FlightController("drone1", cfg)
    adapter._connected = True
    adapter._fc_target_system = 17
    adapter._fc_target_component = 1
    adapter._autopilot_type = "ARDUPILOT"
    adapter._fc_vehicle_type = 2
    adapter._fc_custom_mode = 5
    adapter._fc_heartbeat_ts = time.monotonic()

    sent_messages = []

    async def fake_send_message(msg):
        sent_messages.append(msg)
        # Generic FlightMode.OFFBOARD arrives, but system 17 heartbeat stays in custom_mode=5
        adapter._telemetry.flight_mode = FlightMode.OFFBOARD.name
        adapter._flight_mode_ts = time.monotonic()
        adapter._fc_custom_mode = 5
        adapter._fc_heartbeat_ts = time.monotonic()

    async def fast_sleep(_dt):
        return None

    import DroneOS.adapters.px4_adapter as px4_mod
    monkeypatch.setattr(px4_mod.asyncio, "sleep", fast_sleep)

    adapter.client = SimpleNamespace(
        offboard=SimpleNamespace(is_active=AsyncMock(return_value=False), stop=AsyncMock()),
        mavlink_direct=SimpleNamespace(send_message=fake_send_message),
    )

    with pytest.raises(RuntimeError, match="not confirmed"):
        await adapter.set_mode("GUIDED")
    assert len(sent_messages) == 1
    assert sent_messages[0].target_system_id == 17


@pytest.mark.asyncio
async def test_guided_only_confirmed_by_target_17_heartbeat_not_other_system(monkeypatch):
    import json

    cfg = _make_cfg(mavlink_target_system=17, mavlink_target_component=1)
    adapter = PX4FlightController("drone1", cfg)
    adapter._connected = True
    adapter._fc_target_system = 17
    adapter._fc_target_component = 1
    adapter._autopilot_type = "ARDUPILOT"
    adapter._fc_vehicle_type = 2
    adapter._fc_custom_mode = 5
    adapter._fc_heartbeat_ts = time.monotonic()

    sent_messages = []

    async def fake_send_message(msg):
        sent_messages.append(msg)

        async def post_hb(_name):
            # Different system 41 reports GUIDED (custom_mode=4) -> must NOT confirm!
            yield SimpleNamespace(
                system_id=41,
                component_id=1,
                fields_json=json.dumps({"type": 2, "autopilot": 3, "custom_mode": 4}),
            )
            assert adapter._fc_custom_mode == 5
            # Subsequent fresh GUIDED heartbeat from system 17 -> confirms!
            yield SimpleNamespace(
                system_id=17,
                component_id=1,
                fields_json=json.dumps({"type": 2, "autopilot": 3, "custom_mode": 4}),
            )
            adapter._connected = False

        adapter.client.mavlink_direct.message = post_hb
        await adapter._subscribe_heartbeat()
        adapter._connected = True

    async def fast_sleep(_dt):
        return None

    import DroneOS.adapters.px4_adapter as px4_mod
    monkeypatch.setattr(px4_mod.asyncio, "sleep", fast_sleep)

    adapter.client = SimpleNamespace(
        offboard=SimpleNamespace(is_active=AsyncMock(return_value=False), stop=AsyncMock()),
        mavlink_direct=SimpleNamespace(send_message=fake_send_message),
    )

    assert await adapter.set_mode("GUIDED") is True
    assert len(sent_messages) == 1
    assert sent_messages[0].target_system_id == 17
    assert adapter._fc_custom_mode == 4


@pytest.mark.asyncio
async def test_cached_generic_offboard_does_not_satisfy_already_guided_shortcut(monkeypatch):
    from mavsdk.telemetry import FlightMode

    cfg = _make_cfg(mavlink_target_system=17, mavlink_target_component=1)
    adapter = PX4FlightController("drone1", cfg)
    adapter._connected = True
    adapter._fc_target_system = 17
    adapter._fc_target_component = 1
    adapter._autopilot_type = "ARDUPILOT"
    adapter._fc_vehicle_type = 2
    adapter._fc_custom_mode = 5  # NOT GUIDED
    adapter._fc_heartbeat_ts = time.monotonic()
    # Generic cached OFFBOARD sample is fresh, but bound FC is in custom_mode=5
    adapter._telemetry.flight_mode = FlightMode.OFFBOARD.name
    adapter._flight_mode_ts = time.monotonic()

    sent_messages = []

    async def fake_send_message(msg):
        sent_messages.append(msg)
        adapter._fc_custom_mode = 4
        adapter._fc_heartbeat_ts = time.monotonic()

    async def fast_sleep(_dt):
        return None

    import DroneOS.adapters.px4_adapter as px4_mod
    monkeypatch.setattr(px4_mod.asyncio, "sleep", fast_sleep)

    adapter.client = SimpleNamespace(
        offboard=SimpleNamespace(is_active=AsyncMock(return_value=False), stop=AsyncMock()),
        mavlink_direct=SimpleNamespace(send_message=fake_send_message),
    )

    assert await adapter.set_mode("GUIDED") is True
    # Must NOT take the shortcut; must have sent MAV_CMD_DO_SET_MODE to system 17
    assert len(sent_messages) == 1
    assert sent_messages[0].target_system_id == 17


@pytest.mark.asyncio
async def test_guided_rejects_unsupported_or_unknown_ardupilot_vehicle_type(monkeypatch):
    adapter = PX4FlightController("drone1", _make_cfg(mavlink_target_system=1, mavlink_target_component=1))
    adapter._connected = True
    send_mock = AsyncMock()
    adapter.client = SimpleNamespace(
        offboard=SimpleNamespace(is_active=AsyncMock(return_value=False), stop=AsyncMock(), start=AsyncMock(), set_velocity_body=AsyncMock()),
        mavlink_direct=SimpleNamespace(send_message=send_mock),
    )

    # Unsupported ArduPilot vehicle type (1 = MAV_TYPE_FIXED_WING / ArduPlane)
    adapter._fc_target_system = 1
    adapter._fc_target_component = 1
    adapter._autopilot_type = "ARDUPILOT"
    adapter._fc_vehicle_type = 1
    adapter._fc_heartbeat_ts = time.monotonic()
    with pytest.raises(RuntimeError, match="unsupported or unknown ArduPilot vehicle type"):
        await adapter.set_mode("GUIDED")
    send_mock.assert_not_awaited()

    # Unknown ArduPilot vehicle type (None)
    adapter._fc_vehicle_type = None
    with pytest.raises(RuntimeError, match="unsupported or unknown ArduPilot vehicle type"):
        await adapter.set_mode("GUIDED")
    send_mock.assert_not_awaited()

    # PX4 OFFBOARD still works through its existing path
    async def fast_sleep(_dt):
        return None

    import DroneOS.adapters.px4_adapter as px4_mod
    monkeypatch.setattr(px4_mod.asyncio, "sleep", fast_sleep)

    async def fake_offboard_start():
        adapter._telemetry.flight_mode = "OFFBOARD"
        adapter._flight_mode_ts = time.monotonic()

    adapter.client.offboard.start = fake_offboard_start
    try:
        assert await adapter.set_mode("OFFBOARD") is True
    finally:
        adapter._connected = False
        adapter._stop_mode_keepalive()
