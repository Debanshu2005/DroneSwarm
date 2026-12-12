import asyncio
from types import SimpleNamespace

from DroneOS.adapters.px4_adapter import PX4FlightController
from DroneOS.shared.config.models import FlightConfig


class _FakeTelemetryStream:
    def __init__(self, pos_items, gps_items, fc):
        self._pos_items = pos_items
        self._gps_items = gps_items
        self._fc = fc

    async def position(self):
        for item in self._pos_items:
            yield item
        self._fc._connected = False

    async def gps_info(self):
        for item in self._gps_items:
            yield item
        self._fc._connected = False


def test_px4_position_sets_gps_valid_when_gps_info_absent():
    cfg = FlightConfig(
        adapter_type="px4",
        takeoff_altitude=10.0,
        max_velocity=5.0,
        px4_connection_string="serial:///dev/serial0:115200",
        airsim_host="127.0.0.1",
        airsim_port=41451,
    )
    fc = PX4FlightController("Drone1", cfg)
    fc._connected = True

    async def _run():
        fc.client = SimpleNamespace(
            telemetry=_FakeTelemetryStream(
                pos_items=[SimpleNamespace(latitude_deg=22.3167066, longitude_deg=87.3118989, relative_altitude_m=0.5)],
                gps_items=[],
                fc=fc,
            )
        )
        await fc._subscribe_position()
        assert fc._telemetry.gps_valid is True
        assert fc._telemetry.latitude == 22.3167066
        assert fc._telemetry.longitude == 87.3118989

        # Once gps_info arrives, it remains authoritative and populates satellites
        fc._connected = True
        fc.client = SimpleNamespace(
            telemetry=_FakeTelemetryStream(
                pos_items=[],
                gps_items=[SimpleNamespace(fix_type=SimpleNamespace(name="NO_FIX"), num_satellites=2)],
                fc=fc,
            )
        )
        await fc._subscribe_gps_info()
        assert fc._telemetry.gps_valid is False

    asyncio.run(_run())
