import asyncio
import math
import sys
from types import SimpleNamespace
import pytest

sys.modules.setdefault(
    "airsim",
    SimpleNamespace(
        to_eularian_angles=lambda _q: (0.0, 0.0, 0.0),
        MultirotorClient=object,
    ),
)

from DroneOS.shared.config.models import FlightConfig
from DroneOS.shared.protocol.messages import TelemetryData
from DroneOS.adapters.px4_adapter import PX4FlightController
from DroneOS.adapters.airsim_adapter import AirSimFlightController


def _make_flight_config(adapter_type="px4"):
    return FlightConfig(
        adapter_type=adapter_type,
        px4_connection_string="udp://:14540",
        airsim_host="127.0.0.1",
        airsim_port=41451,
        vehicle_name="Drone1",
        takeoff_altitude=2.5,
        max_velocity=5.0,
    )


def test_telemetry_data_defaults():
    t = TelemetryData(flight_mode="HOLD")
    assert t.satellites is None
    assert t.hdop is None


@pytest.mark.asyncio
async def test_px4_adapter_satellites_and_hdop_filtering():
    adapter = PX4FlightController("drone1", _make_flight_config("px4"))
    adapter._connected = True

    gps_items = [
        SimpleNamespace(fix_type=SimpleNamespace(name="FIX_3D"), num_satellites=12),
        SimpleNamespace(fix_type=SimpleNamespace(name="FIX_3D"), num_satellites=-1),
    ]
    raw_items = [
        SimpleNamespace(hdop=0.85),
        SimpleNamespace(hdop=float("nan")),
        SimpleNamespace(hdop=0.0),
        SimpleNamespace(hdop=-1.5),
    ]

    async def gps_gen():
        for item in gps_items:
            yield item
        adapter._connected = False

    async def raw_gen():
        for item in raw_items:
            if item.hdop == 0.85:
                yield item
                assert adapter._telemetry.hdop == pytest.approx(0.85)
            else:
                yield item
                assert adapter._telemetry.hdop is None
        adapter._connected = False

    adapter.client = SimpleNamespace(
        telemetry=SimpleNamespace(
            gps_info=gps_gen,
            raw_gps=raw_gen,
        )
    )

    await adapter._subscribe_gps_info()
    # Last item had num_satellites=-1, so rejected -> None; check valid item directly too
    assert adapter._telemetry.satellites is None

    adapter._connected = True
    gps_items[:] = [SimpleNamespace(fix_type=SimpleNamespace(name="FIX_3D"), num_satellites=14)]
    await adapter._subscribe_gps_info()
    assert adapter._telemetry.satellites == 14
    assert adapter._telemetry.gps_valid is True

    adapter._connected = True
    await adapter._subscribe_raw_gps()
    assert adapter._telemetry.hdop is None


@pytest.mark.asyncio
async def test_airsim_adapter_hdop_and_failure_resilience():
    adapter = AirSimFlightController("drone1", _make_flight_config("airsim"))
    adapter._connected = True

    def make_state():
        return SimpleNamespace(
            gps_location=SimpleNamespace(latitude=47.64, longitude=-122.14),
            kinematics_estimated=SimpleNamespace(
                position=SimpleNamespace(z_val=-5.0),
                linear_velocity=SimpleNamespace(x_val=0.0, y_val=0.0, z_val=0.0),
                orientation=SimpleNamespace(w_val=1.0, x_val=0.0, y_val=0.0, z_val=0.0),
            ),
            can_arm=True,
            landed_state=1,
        )

    step = {"n": 0}

    def get_state(_veh):
        step["n"] += 1
        if step["n"] >= 4:
            adapter._connected = False
        return make_state()

    def get_gps(_name, _veh):
        if step["n"] == 1:
            return SimpleNamespace(gnss=SimpleNamespace(eph=1.25))
        if step["n"] == 2:
            return SimpleNamespace(gnss=SimpleNamespace(eph=float("nan")))
        raise RuntimeError("GPS RPC failed")

    adapter._telem_client = SimpleNamespace(
        getMultirotorState=get_state,
        getGpsData=get_gps,
    )

    observed_hdops = []
    orig_sleep = asyncio.sleep

    async def fast_sleep(_dt):
        observed_hdops.append(adapter._telemetry.hdop)
        await orig_sleep(0)

    # Run _telemetry_loop briefly by monkeypatching asyncio.sleep in airsim_adapter module
    import DroneOS.adapters.airsim_adapter as airsim_mod
    saved_sleep = airsim_mod.asyncio.sleep
    airsim_mod.asyncio.sleep = fast_sleep
    try:
        await adapter._telemetry_loop()
    finally:
        airsim_mod.asyncio.sleep = saved_sleep

    assert observed_hdops[0] == pytest.approx(1.25)
    assert observed_hdops[1] is None  # NaN ignored
    assert observed_hdops[2] is None  # exception did not break telemetry loop
    assert adapter._telemetry.satellites is None
    assert adapter._telemetry.latitude == pytest.approx(47.64)
