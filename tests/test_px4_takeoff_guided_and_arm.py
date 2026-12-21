from types import SimpleNamespace
import pytest

from DroneOS.shared.config.models import FlightConfig
from DroneOS.adapters.px4_adapter import PX4FlightController


def _make_cfg():
    return FlightConfig(
        adapter_type="px4",
        px4_connection_string="udp://:14540",
        airsim_host="127.0.0.1",
        airsim_port=41451,
        vehicle_name="Drone1",
        takeoff_altitude=2.5,
        max_velocity=5.0,
    )


@pytest.mark.asyncio
async def test_takeoff_switches_to_guided_and_tolerates_set_takeoff_alt_error():
    adapter = PX4FlightController("drone1", _make_cfg())
    adapter._connected = True
    adapter._telemetry.gps_valid = True
    adapter._telemetry.armed_state = "ARMED"
    adapter._telemetry.flight_mode = "LOITER"

    calls = []

    async def fake_set_mode(mode):
        calls.append(("set_mode", mode))
        adapter._telemetry.flight_mode = "GUIDED"
        return True

    async def fake_set_takeoff_altitude(_alt):
        calls.append(("set_takeoff_altitude", _alt))
        raise RuntimeError("COMMAND_DENIED")

    async def fake_takeoff():
        calls.append(("takeoff", None))

    adapter.set_mode = fake_set_mode
    adapter.client = SimpleNamespace(
        action=SimpleNamespace(
            set_takeoff_altitude=fake_set_takeoff_altitude,
            takeoff=fake_takeoff,
        )
    )

    ok = await adapter.takeoff(2.0)
    assert ok is True
    assert calls == [
        ("set_mode", "GUIDED"),
        ("set_takeoff_altitude", 2.0),
        ("takeoff", None),
    ]


@pytest.mark.asyncio
async def test_takeoff_rejects_when_disarmed():
    adapter = PX4FlightController("drone1", _make_cfg())
    adapter._connected = True
    adapter._telemetry.gps_valid = True
    adapter._telemetry.armed_state = "DISARMED"

    with pytest.raises(RuntimeError, match="DISARMED"):
        await adapter.takeoff(2.0)


@pytest.mark.asyncio
async def test_arm_timeout_rejects_when_telemetry_stays_disarmed(monkeypatch):
    adapter = PX4FlightController("drone1", _make_cfg())
    adapter._connected = True
    adapter._telemetry.armed_state = "DISARMED"

    async def fake_arm():
        raise RuntimeError("TIMEOUT: 'Timeout'")

    async def fast_sleep(_dt):
        return None

    import DroneOS.adapters.px4_adapter as px4_mod
    monkeypatch.setattr(px4_mod.asyncio, "sleep", fast_sleep)

    adapter.client = SimpleNamespace(action=SimpleNamespace(arm=fake_arm))

    with pytest.raises(RuntimeError, match="DISARMED"):
        await adapter.arm()
