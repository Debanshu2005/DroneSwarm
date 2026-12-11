import asyncio
import time
from unittest.mock import AsyncMock, MagicMock

import numpy as np
import pytest

from DroneOS.perception.pipeline import PerceptionPipeline
from DroneOS.perception.types import Frame
from DroneOS.shared.config.models import PerceptionConfig
from DroneOS.shared.protocol.messages import TelemetryData


def _make_telem(armed_state: str) -> TelemetryData:
    return TelemetryData(
        drone_id="drone1",
        timestamp=time.time(),
        latitude=28.545,
        longitude=77.192,
        altitude=6.0,
        roll=0.0,
        pitch=0.0,
        yaw=0.0,
        heading=0.0,
        flight_mode="OFFBOARD",
        armed_state=armed_state,
        gps_valid=True,
    )


@pytest.mark.asyncio
async def test_capture_and_inference_idle_while_disarmed_then_run_when_armed():
    """With require_armed=True (default), disarmed drones neither capture nor run inference."""
    cfg = PerceptionConfig(enabled=True, decoupled_capture=True, require_armed=True)
    assert cfg.require_armed is True

    state = {"armed": "DISARMED"}
    fc = MagicMock()

    async def _get_telem():
        return _make_telem(state["armed"])

    fc.get_telemetry = _get_telem

    frame_src = MagicMock()
    frame_src.is_synthetic = False
    frame_src.get_frame = AsyncMock(
        return_value=Frame(image=np.zeros((64, 64, 3), dtype=np.uint8), timestamp=time.time())
    )

    detector = MagicMock()
    detector._available = True
    detector.get_status.return_value = ("OK", "")
    detector.detect = AsyncMock(return_value=[])

    pipe = PerceptionPipeline("drone1", frame_src, detector, fc, MagicMock(), cfg)
    pipe.start_capture()
    await asyncio.sleep(0.05)

    # Disarmed: no frames captured, and step rejects before inference
    assert frame_src.get_frame.await_count == 0
    await pipe._step()
    assert pipe.last_rejection_reason is not None
    assert pipe.last_rejection_reason.startswith("VEHICLE_NOT_ARMED")
    assert detector.detect.await_count == 0

    # Arm the drone: capture and inference resume automatically
    state["armed"] = "ARMED"
    await asyncio.sleep(0.15)
    assert frame_src.get_frame.await_count >= 1
    await pipe._step()
    assert detector.detect.await_count >= 1

    await pipe.stop(close_detector=False, close_source=False)


@pytest.mark.asyncio
async def test_allow_disarmed_test_run_bypasses_armed_gate():
    """With require_armed=False (test run), disarmed drone still captures and runs inference."""
    cfg = PerceptionConfig(enabled=True, decoupled_capture=False, require_armed=False)

    fc = MagicMock()
    fc.get_telemetry = AsyncMock(return_value=_make_telem("DISARMED"))

    frame_src = MagicMock()
    frame_src.is_synthetic = False
    frame_src.get_frame = AsyncMock(
        return_value=Frame(image=np.zeros((64, 64, 3), dtype=np.uint8), timestamp=time.time())
    )

    detector = MagicMock()
    detector._available = True
    detector.get_status.return_value = ("OK", "")
    detector.detect = AsyncMock(return_value=[])

    pipe = PerceptionPipeline("drone1", frame_src, detector, fc, MagicMock(), cfg)
    await pipe._step()
    assert detector.detect.await_count == 1
