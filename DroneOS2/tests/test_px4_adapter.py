import asyncio
import time
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from DroneOS2.adapters.px4_adapter import PX4FlightController
from DroneOS2.shared.config.models import FlightConfig
from DroneOS2.shared.protocol.messages import TelemetryData


@pytest.fixture
def base_config():
    return FlightConfig(
        adapter_type="px4",
        takeoff_altitude=10.0,
        max_velocity=5.0,
        px4_connection_string="serial:///dev/serial0:57600",
        airsim_host="127.0.0.1",
        airsim_port=41451,
        airsim_timeout=5.0,
        airsim_retry_count=3,
    )


@pytest.mark.asyncio
async def test_explicit_serial_configuration(base_config, monkeypatch):
    fc = PX4FlightController("drone3", base_config)

    glob_mock = MagicMock()
    monkeypatch.setattr("glob.glob", glob_mock)

    mock_system = MagicMock()

    async def mock_wait_for(coro, timeout):
        if asyncio.iscoroutine(coro):
            coro.close()
        return True

    monkeypatch.setattr(asyncio, "wait_for", mock_wait_for)

    with patch("DroneOS2.adapters.px4_adapter.System", return_value=mock_system):
        await fc.connect()
        glob_mock.assert_not_called()
        mock_system.connect.assert_called_once_with(system_address="serial:///dev/serial0:57600")
        await fc.disconnect()


@pytest.mark.asyncio
async def test_auto_serial_fallback_preserved(base_config, monkeypatch):
    base_config.px4_connection_string = "serial://auto:115200"
    fc = PX4FlightController("drone3", base_config)

    glob_mock = MagicMock(return_value=["/dev/ttyUSB0"])
    monkeypatch.setattr("glob.glob", glob_mock)

    mock_system = MagicMock()

    async def mock_wait_for(coro, timeout):
        if asyncio.iscoroutine(coro):
            coro.close()
        return True

    monkeypatch.setattr(asyncio, "wait_for", mock_wait_for)

    with patch("DroneOS2.adapters.px4_adapter.System", return_value=mock_system):
        await fc.connect()
        assert glob_mock.called
        mock_system.connect.assert_called_once_with(system_address="serial:///dev/ttyUSB0:115200")
        await fc.disconnect()


@pytest.mark.asyncio
async def test_arm_rejection_includes_prearm_context(base_config):
    class FakeActionError(Exception):
        pass

    fc = PX4FlightController("drone3", base_config)
    fc._connected = True
    fc._telemetry = TelemetryData(
        flight_mode="HOLD",
        status_text="PreArm: GPS fix required",
        is_armable=False,
        gps_valid=False,
        local_pos_valid=True,
        global_pos_valid=False,
        home_valid=False,
        battery_level=92.0,
        armed_state="DISARMED",
    )
    fc.client = MagicMock()
    fc.client.action.arm.side_effect = FakeActionError("FAILED")

    with pytest.raises(RuntimeError) as exc_info:
        await fc.arm()

    message = str(exc_info.value)
    assert "Pixhawk rejected ARM request" in message
    assert "PreArm: GPS fix required" in message
    assert "is_armable=False" in message
    assert "gps_valid=False" in message


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("requested_mode", "reported_mode"),
    [
        ("LOITER", "HOLD"),
        ("RTL", "RETURN_TO_LAUNCH"),
        ("OFFBOARD", "GUIDED"),
        ("ALTITUDE", "ALTCTL"),
    ],
)
async def test_set_mode_accepts_px4_telemetry_aliases(base_config, requested_mode, reported_mode, monkeypatch):
    fc = PX4FlightController("drone1", base_config)
    fc._connected = True

    async def mark_fresh(*_args, **_kwargs):
        fc._flight_mode_ts = time.monotonic()

    fc.client = MagicMock()
    fc.client.action.hold = AsyncMock(side_effect=mark_fresh)
    fc.client.action.return_to_launch = AsyncMock(side_effect=mark_fresh)
    fc.client.offboard.set_velocity_body = AsyncMock()
    fc.client.offboard.start = AsyncMock(side_effect=mark_fresh)
    fc.client.manual_control.set_manual_control_input = AsyncMock()
    fc.client.manual_control.start_altitude_control = AsyncMock(side_effect=mark_fresh)

    orig_sleep = asyncio.sleep

    async def fast_sleep(_dt):
        await orig_sleep(0)

    import DroneOS2.adapters.px4_adapter as px4_mod
    monkeypatch.setattr(px4_mod.asyncio, "sleep", fast_sleep)

    async def mock_get_telemetry():
        return TelemetryData(flight_mode=reported_mode)

    fc.get_telemetry = mock_get_telemetry

    try:
        assert await fc.set_mode(requested_mode) is True
    finally:
        fc._connected = False
        fc._stop_mode_keepalive()


@pytest.mark.asyncio
async def test_set_mode_confirmation_timeout_raises_unconfirmed(base_config, monkeypatch):
    fc = PX4FlightController("drone1", base_config)
    fc._connected = True
    fc.client = MagicMock()
    fc.client.action.hold = AsyncMock()

    async def mock_get_telemetry():
        return TelemetryData(flight_mode="STABILIZE")

    fc.get_telemetry = mock_get_telemetry

    async def fast_sleep(_dt):
        return None

    import DroneOS2.adapters.px4_adapter as px4_mod
    monkeypatch.setattr(px4_mod.asyncio, "sleep", fast_sleep)

    with pytest.raises(RuntimeError, match="not confirmed"):
        await fc.set_mode("LOITER")


@pytest.mark.asyncio
async def test_set_mode_raises_on_unsupported_modes(base_config):
    fc = PX4FlightController("drone1", base_config)
    fc._connected = True
    fc.client = MagicMock()
    fc.client.action.hold = AsyncMock()

    with pytest.raises(RuntimeError) as exc_info_auto:
        await fc.set_mode("AUTO")
    assert "AUTO mode requires an uploaded mission" in str(exc_info_auto.value)

    with pytest.raises(RuntimeError) as exc_info_stab:
        await fc.set_mode("STABILIZE")
    assert "cannot currently be set via this interface" in str(exc_info_stab.value)

    fc.client.action.hold.assert_not_called()
    fc.client.manual_control.set_manual_control_input.assert_not_called()
    fc.client.manual_control.start_altitude_control.assert_not_called()
