"""Regression tests verifying CommandWriter exception reasons reach FAILED lifecycle events."""

import asyncio
import importlib
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest


@pytest.mark.parametrize("pkg", ["DroneOS", "DroneOS1", "DroneOS2", "DroneOS3"])
@pytest.mark.asyncio
async def test_exact_exception_reason_reaches_failed_lifecycle(pkg):
    ch_mod = importlib.import_module(f"{pkg}.core.command_handler")
    fp_mod = importlib.import_module(f"{pkg}.core.flight_pipeline")
    fs_mod = importlib.import_module(f"{pkg}.core.flight_state")
    fm_mod = importlib.import_module(f"{pkg}.core.flight_manager")
    msg_mod = importlib.import_module(f"{pkg}.shared.protocol.messages")

    fc = MagicMock()
    fc.vehicle_name = "Drone1"
    fc.requires_async_takeoff_confirm = False
    fc.get_telemetry = AsyncMock(return_value=SimpleNamespace(armed_state="ARMED", timestamp=1e12, relative_altitude=0.0))
    fc.takeoff = AsyncMock(
        side_effect=RuntimeError("Cannot takeoff: neither a fresh 3D GPS fix nor a fresh valid local position (EKF) is available.")
    )

    state_store = fs_mod.FlightStateStore()
    flight_manager = fm_mod.FlightManager(fc, state_store)
    flight_manager.max_altitude = 120.0
    cfg = SimpleNamespace(pipeline_hz=20.0, max_altitude=120.0)
    pipeline = fp_mod.FlightPipeline(state_store, fc, cfg, MagicMock())

    handler = ch_mod.CommandHandler("drone1", flight_controller=fc)
    handler.network = MagicMock(broadcast_message=AsyncMock())
    handler.flight_manager = flight_manager
    handler.register_handler(msg_mod.CommandAction.TAKEOFF, flight_manager.takeoff)
    pipeline.on_intent_result = handler.on_pipeline_intent_result

    lifecycle = []
    handler._send_lifecycle = lambda sender_id, action, stage, reason=None, cmd_id=None: lifecycle.append(
        {"stage": stage, "reason": reason, "cmd_id": cmd_id}
    )

    msg = msg_mod.ControlMessage(
        sender_id="gs_mobile_01",
        target_id="drone1",
        timestamp=1.0,
        action=msg_mod.CommandAction.TAKEOFF,
        params={"altitude_m": 0.5},
        cmd_id="cmd_err_1",
    )

    task = asyncio.create_task(handler.handle_command(msg))
    await asyncio.sleep(0.05)
    winning = state_store.active_intents[fp_mod.IntentSource.MANUAL]
    await pipeline._run_writer(winning, winning, pipeline._writer_epoch)
    ok = await task

    assert ok is False
    failed = [e for e in lifecycle if e["stage"] == "FAILED"]
    assert len(failed) == 1
    assert failed[0]["cmd_id"] == "cmd_err_1"
    assert failed[0]["reason"] == "Cannot takeoff: neither a fresh 3D GPS fix nor a fresh valid local position (EKF) is available."


@pytest.mark.parametrize("pkg", ["DroneOS", "DroneOS1", "DroneOS2", "DroneOS3"])
@pytest.mark.asyncio
async def test_next_command_does_not_inherit_previous_failure_reason(pkg):
    ch_mod = importlib.import_module(f"{pkg}.core.command_handler")
    fp_mod = importlib.import_module(f"{pkg}.core.flight_pipeline")
    fs_mod = importlib.import_module(f"{pkg}.core.flight_state")
    fm_mod = importlib.import_module(f"{pkg}.core.flight_manager")
    msg_mod = importlib.import_module(f"{pkg}.shared.protocol.messages")

    fc = MagicMock()
    fc.vehicle_name = "Drone1"
    fc.requires_async_takeoff_confirm = False
    fc.get_telemetry = AsyncMock(return_value=SimpleNamespace(armed_state="ARMED", timestamp=1e12, relative_altitude=0.0))
    fc.takeoff = AsyncMock(side_effect=[RuntimeError("Specific takeoff rejection"), False])

    state_store = fs_mod.FlightStateStore()
    flight_manager = fm_mod.FlightManager(fc, state_store)
    flight_manager.max_altitude = 120.0
    cfg = SimpleNamespace(pipeline_hz=20.0, max_altitude=120.0)
    pipeline = fp_mod.FlightPipeline(state_store, fc, cfg, MagicMock())

    handler = ch_mod.CommandHandler("drone1", flight_controller=fc)
    handler.network = MagicMock(broadcast_message=AsyncMock())
    handler.flight_manager = flight_manager
    handler.register_handler(msg_mod.CommandAction.TAKEOFF, flight_manager.takeoff)
    pipeline.on_intent_result = handler.on_pipeline_intent_result

    lifecycle = []
    handler._send_lifecycle = lambda sender_id, action, stage, reason=None, cmd_id=None: lifecycle.append(
        {"stage": stage, "reason": reason, "cmd_id": cmd_id}
    )

    for cid in ("cmd_1", "cmd_2"):
        msg = msg_mod.ControlMessage(
            sender_id="gs_mobile_01",
            target_id="drone1",
            timestamp=1.0,
            action=msg_mod.CommandAction.TAKEOFF,
            params={"altitude_m": 0.5},
            cmd_id=cid,
        )
        task = asyncio.create_task(handler.handle_command(msg))
        await asyncio.sleep(0.05)
        winning = state_store.active_intents[fp_mod.IntentSource.MANUAL]
        await pipeline._run_writer(winning, winning, pipeline._writer_epoch)
        assert await task is False

    failed = [e for e in lifecycle if e["stage"] == "FAILED"]
    assert failed == [
        {"stage": "FAILED", "reason": "Specific takeoff rejection", "cmd_id": "cmd_1"},
        {"stage": "FAILED", "reason": "Flight-controller returned failure.", "cmd_id": "cmd_2"},
    ]


@pytest.mark.parametrize("pkg", ["DroneOS", "DroneOS1", "DroneOS2", "DroneOS3"])
@pytest.mark.asyncio
async def test_fallback_when_reason_capture_raises(pkg):
    fp_mod = importlib.import_module(f"{pkg}.core.flight_pipeline")

    class BrokenDict(dict):
        def __setitem__(self, key, value):
            if key == "_failure_reason":
                raise RuntimeError("cannot record reason")
            super().__setitem__(key, value)

    fc = MagicMock()
    fc.takeoff = AsyncMock(side_effect=RuntimeError("boom"))
    writer = fp_mod.CommandWriter(fc)
    intent = fp_mod.FlightIntent(fp_mod.IntentSource.MANUAL, fp_mod.IntentAction.TAKEOFF, params=BrokenDict(altitude=2.0))

    result = await writer.execute(intent)
    assert result is False
    assert "_failure_reason" not in intent.params
