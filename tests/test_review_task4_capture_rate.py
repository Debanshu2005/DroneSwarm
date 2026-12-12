import asyncio
import time
from types import SimpleNamespace
from unittest.mock import MagicMock

import numpy as np
import pytest

from DroneOS.perception.pipeline import PerceptionPipeline
from DroneOS.shared.config.models import PerceptionConfig


class _CountingFrameSource:
    def __init__(self, return_none: bool):
        self.return_none = return_none
        self.calls = 0

    async def get_frame(self):
        self.calls += 1
        if self.return_none:
            return None
        return SimpleNamespace(
            image=np.zeros((32, 32, 3), dtype=np.uint8),
            timestamp=time.monotonic(),
            frame_id=self.calls,
            metadata={},
        )


@pytest.mark.parametrize("return_none", [True, False])
def test_capture_max_fps_caps_both_none_and_frame_reads(return_none: bool):
    src = _CountingFrameSource(return_none=return_none)
    fc = MagicMock()

    async def _get_telem():
        return SimpleNamespace(armed_state="ARMED", gps_valid=True, altitude=5.0, roll=0.0, pitch=0.0, latitude=47.64, longitude=-122.14)

    fc.get_telemetry = _get_telem
    net = MagicMock()
    det = MagicMock()
    cfg = PerceptionConfig(enabled=True, decoupled_capture=True, capture_max_fps=5.0, require_armed=False)
    pipe = PerceptionPipeline(
        drone_id="drone1",
        frame_source=src,
        detector=det,
        flight_controller=fc,
        network_adapter=net,
        config=cfg,
    )

    async def _run():
        pipe.start_capture()
        await asyncio.sleep(1.05)
        await pipe.stop_capture()

    asyncio.run(_run())
    assert 3 <= src.calls <= 7, f"Expected ~5 calls/s at capture_max_fps=5 (return_none={return_none}), got {src.calls}"
