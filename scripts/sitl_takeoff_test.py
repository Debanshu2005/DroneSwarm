"""
ArduPilot SITL end-to-end takeoff test suite via PhoneOS Relay WebSocket + pymavlink.

Tests:
  a. Arm, take off to 2 m and 10 m: succeeds, no automatic LAND. (x5)
  b. Arm in LOITER, then take off: switches to GUIDED, no false pilot takeover. (x5)
  c. Switch to LOITER mid-climb (RC throttle 1500): FAILED reports takeover, no LAND sent. (x5)
  d. Force a climb timeout without changing mode: LAND is sent.
  e. Send LAND, then separately RTL, mid-climb: each preempts take-off.
  f. Take off with simulated GPS disabled: rejected with a clear reason.
"""

import argparse
import asyncio
import json
import sys
import time
import uuid
from typing import Any, Dict, List, Optional, Tuple

from pymavlink import mavutil
import websockets

TERMINAL_STAGES = {"ACCEPTED", "REJECTED", "TIMEOUT", "FAILED"}

COPTER_MODE_LOITER = 5
COPTER_MODE_GUIDED = 4


class SitlMavlinkHelper:
    def __init__(self, conn_str: str):
        self.conn_str = conn_str
        self.mav = mavutil.mavlink_connection(conn_str, source_system=250, source_component=190)
        hb = self.mav.wait_heartbeat(timeout=10)
        if hb is None:
            raise RuntimeError(f"No MAVLink heartbeat received on {conn_str}")
        self.target_sys = self.mav.target_system
        self.target_comp = self.mav.target_component
        # Request data streams so VFR_HUD / GLOBAL_POSITION_INT / GPS_RAW_INT arrive promptly
        self.mav.mav.request_data_stream_send(
            self.target_sys,
            self.target_comp,
            mavutil.mavlink.MAV_DATA_STREAM_ALL,
            10,
            1,
        )

    def drain(self) -> None:
        while self.mav.recv_match(blocking=False) is not None:
            pass

    def set_mode_custom(self, custom_mode: int) -> None:
        self.mav.mav.command_long_send(
            self.target_sys,
            self.target_comp,
            mavutil.mavlink.MAV_CMD_DO_SET_MODE,
            0,
            1.0,  # MAV_MODE_FLAG_CUSTOM_MODE_ENABLED
            float(custom_mode),
            0.0, 0.0, 0.0, 0.0, 0.0,
        )

    def send_rc_throttle_neutral(self, throttle_pwm: int = 1500) -> None:
        # Channels 1..4: roll=1500, pitch=1500, throttle=1500, yaw=1500; 5..8=0 (ignore)
        self.mav.mav.rc_channels_override_send(
            self.target_sys,
            self.target_comp,
            1500, 1500, throttle_pwm, 1500, 0, 0, 0, 0,
        )

    def release_rc_override(self) -> None:
        self.mav.mav.rc_channels_override_send(
            self.target_sys,
            self.target_comp,
            0, 0, 0, 0, 0, 0, 0, 0,
        )

    def set_param(self, name: str, value: float, param_type: int = mavutil.mavlink.MAV_PARAM_TYPE_INT8) -> None:
        self.mav.mav.param_set_send(
            self.target_sys,
            self.target_comp,
            name.encode("ascii"),
            float(value),
            param_type,
        )

    def get_heartbeat_mode(self, timeout: float = 3.0) -> Optional[int]:
        self.drain()
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            remaining = max(0.05, deadline - time.monotonic())
            msg = self.mav.recv_match(type="HEARTBEAT", blocking=True, timeout=remaining)
            if msg is None:
                return None
            if msg.get_srcSystem() == self.target_sys and getattr(msg, "autopilot", None) == 3:
                return int(msg.custom_mode)
        return None


class RelayClient:
    def __init__(self, ws_url: str, target_id: str = "drone1", sender_id: str = "gs_mobile_01"):
        self.ws_url = ws_url
        self.target_id = target_id
        self.sender_id = sender_id
        self.ws = None
        self._recv_task: Optional[asyncio.Task] = None
        self._hb_task: Optional[asyncio.Task] = None
        self.latest_telemetry: Dict[str, Any] = {}
        self.lifecycle_events: Dict[str, List[Dict[str, Any]]] = {}
        self._waiters: Dict[str, asyncio.Event] = {}

    async def __aenter__(self):
        self.ws = await websockets.connect(self.ws_url)
        self._recv_task = asyncio.create_task(self._recv_loop())
        self._hb_task = asyncio.create_task(self._hb_loop())
        # Wait for initial telemetry
        deadline = time.monotonic() + 10.0
        while not self.latest_telemetry and time.monotonic() < deadline:
            await asyncio.sleep(0.1)
        if not self.latest_telemetry:
            raise RuntimeError("No telemetry received from relay WebSocket")
        return self

    async def __aexit__(self, exc_type, exc, tb):
        for t in (self._hb_task, self._recv_task):
            if t and not t.done():
                t.cancel()
        if self.ws is not None:
            await self.ws.close()

    async def _hb_loop(self):
        while True:
            try:
                hb = {
                    "msg_type": "heartbeat",
                    "sender_id": self.sender_id,
                    "timestamp": time.time(),
                    "status": "active",
                }
                await self.ws.send(json.dumps(hb))
                await asyncio.sleep(1.0)
            except asyncio.CancelledError:
                raise
            except Exception:
                await asyncio.sleep(0.5)

    async def _recv_loop(self):
        while True:
            try:
                raw = await self.ws.recv()
                msg = json.loads(raw)
                mtype = msg.get("msg_type")
                if mtype == "telemetry" and msg.get("sender_id") == self.target_id:
                    self.latest_telemetry = msg.get("telemetry") or {}
                elif mtype == "command_lifecycle" and msg.get("sender_id") == self.target_id:
                    cid = msg.get("cmd_id")
                    if cid:
                        self.lifecycle_events.setdefault(cid, []).append(msg)
                        if msg.get("stage") in TERMINAL_STAGES and cid in self._waiters:
                            self._waiters[cid].set()
            except asyncio.CancelledError:
                raise
            except Exception:
                await asyncio.sleep(0.1)

    async def send_command(
        self,
        action: str,
        params: Optional[Dict[str, Any]] = None,
        timeout: float = 50.0,
    ) -> Tuple[str, List[Dict[str, Any]]]:
        cmd_id = f"sitl_{action}_{uuid.uuid4().hex[:8]}"
        ev = asyncio.Event()
        self._waiters[cmd_id] = ev
        self.lifecycle_events[cmd_id] = []
        payload = {
            "msg_type": "control",
            "sender_id": self.sender_id,
            "target_id": self.target_id,
            "timestamp": time.time(),
            "action": action,
            "params": params or {},
            "cmd_id": cmd_id,
        }
        await self.ws.send(json.dumps(payload))
        await asyncio.wait_for(ev.wait(), timeout=timeout)
        return cmd_id, self.lifecycle_events[cmd_id]

    def start_command(self, action: str, params: Optional[Dict[str, Any]] = None) -> asyncio.Task:
        return asyncio.create_task(self.send_command(action, params=params))

    async def wait_telemetry(self, predicate, timeout: float = 30.0, desc: str = "condition") -> Dict[str, Any]:
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            t = self.latest_telemetry
            if t and predicate(t):
                return t
            await asyncio.sleep(0.1)
        raise TimeoutError(f"Timed out waiting for telemetry {desc}; last={self.latest_telemetry}")


async def land_and_wait_disarmed(client: RelayClient, mav: SitlMavlinkHelper) -> None:
    mav.release_rc_override()
    t = client.latest_telemetry
    if t.get("armed_state") == "ARMED":
        cid, events = await client.send_command("land", timeout=30.0)
        stage = events[-1]["stage"]
        if stage != "ACCEPTED":
            raise RuntimeError(f"Cleanup LAND failed ({cid}): {events}")
        await client.wait_telemetry(
            lambda tel: tel.get("armed_state") == "DISARMED" or (tel.get("altitude") is not None and tel["altitude"] < 0.25 and tel.get("landed_state") == "ON_GROUND"),
            timeout=180.0,
            desc="vehicle landed/disarmed",
        )
        # Ensure disarmed if ArduCopter auto-disarm delay hasn't elapsed yet
        if client.latest_telemetry.get("armed_state") == "ARMED":
            await client.wait_telemetry(lambda tel: tel.get("armed_state") == "DISARMED", timeout=20.0, desc="auto-disarm")


async def run_test_a(client: RelayClient, mav: SitlMavlinkHelper, run_idx: int) -> None:
    for alt_m in (2.0, 10.0):
        await land_and_wait_disarmed(client, mav)
        mav.set_mode_custom(COPTER_MODE_GUIDED)
        await client.wait_telemetry(lambda t: t.get("flight_mode") in ("GUIDED", "OFFBOARD"), timeout=10.0, desc="GUIDED mode")
        _, arm_ev = await client.send_command("arm", timeout=20.0)
        assert arm_ev[-1]["stage"] == "ACCEPTED", f"a[{run_idx}] alt={alt_m} ARM failed: {arm_ev}"
        await client.wait_telemetry(lambda t: t.get("armed_state") == "ARMED", timeout=10.0, desc="ARMED")

        _, to_ev = await client.send_command("takeoff", params={"altitude_m": alt_m}, timeout=50.0)
        assert to_ev[-1]["stage"] == "ACCEPTED", f"a[{run_idx}] alt={alt_m} TAKEOFF failed: {to_ev}"
        # Confirm no automatic LAND for 3 seconds after ACCEPTED
        await asyncio.sleep(3.0)
        mode = client.latest_telemetry.get("flight_mode")
        cur_alt = client.latest_telemetry.get("altitude") or 0.0
        assert mode in ("GUIDED", "OFFBOARD"), f"a[{run_idx}] alt={alt_m} unexpected mode after takeoff: {mode}"
        assert cur_alt >= 0.8 * alt_m, f"a[{run_idx}] alt={alt_m} altitude too low: {cur_alt}"
    await land_and_wait_disarmed(client, mav)
    print(f"[PASS] a[{run_idx}]: armed, took off to 2m and 10m, no auto-LAND")


async def run_test_b(client: RelayClient, mav: SitlMavlinkHelper, run_idx: int) -> None:
    await land_and_wait_disarmed(client, mav)
    mav.set_mode_custom(COPTER_MODE_LOITER)
    await client.wait_telemetry(lambda t: t.get("flight_mode") in ("HOLD", "LOITER"), timeout=10.0, desc="LOITER mode")
    _, arm_ev = await client.send_command("arm", timeout=20.0)
    assert arm_ev[-1]["stage"] == "ACCEPTED", f"b[{run_idx}] ARM in LOITER failed: {arm_ev}"
    await client.wait_telemetry(lambda t: t.get("armed_state") == "ARMED", timeout=10.0, desc="ARMED")

    _, to_ev = await client.send_command("takeoff", params={"altitude_m": 4.0}, timeout=50.0)
    assert to_ev[-1]["stage"] == "ACCEPTED", f"b[{run_idx}] TAKEOFF from LOITER failed: {to_ev}"
    assert not any("takeover" in (e.get("reason") or "").lower() for e in to_ev), f"b[{run_idx}] false pilot takeover: {to_ev}"
    assert mav.get_heartbeat_mode() == COPTER_MODE_GUIDED, f"b[{run_idx}] FC not in GUIDED"
    await land_and_wait_disarmed(client, mav)
    print(f"[PASS] b[{run_idx}]: armed in LOITER, takeoff switched to GUIDED without false takeover")


async def run_test_c(client: RelayClient, mav: SitlMavlinkHelper, run_idx: int) -> None:
    await land_and_wait_disarmed(client, mav)
    mav.set_mode_custom(COPTER_MODE_GUIDED)
    await client.wait_telemetry(lambda t: t.get("flight_mode") in ("GUIDED", "OFFBOARD"), timeout=10.0, desc="GUIDED mode")
    _, arm_ev = await client.send_command("arm", timeout=20.0)
    assert arm_ev[-1]["stage"] == "ACCEPTED", f"c[{run_idx}] ARM failed: {arm_ev}"
    await client.wait_telemetry(lambda t: t.get("armed_state") == "ARMED", timeout=10.0, desc="ARMED")

    to_task = client.start_command("takeoff", params={"altitude_m": 15.0})
    # Wait until airborne / climbing above 0.5m, then switch to LOITER with RC throttle 1500
    await client.wait_telemetry(lambda t: (t.get("altitude") or 0.0) >= 0.5, timeout=15.0, desc="mid-climb >=0.5m")
    mav.send_rc_throttle_neutral(1500)
    mav.set_mode_custom(COPTER_MODE_LOITER)

    _, to_ev = await asyncio.wait_for(to_task, timeout=20.0)
    last = to_ev[-1]
    assert last["stage"] == "FAILED", f"c[{run_idx}] expected FAILED, got: {to_ev}"
    assert "takeover" in (last.get("reason") or "").lower(), f"c[{run_idx}] expected takeover reason, got: {to_ev}"
    await asyncio.sleep(2.0)
    assert mav.get_heartbeat_mode() == COPTER_MODE_LOITER, f"c[{run_idx}] expected FC to stay in LOITER (no LAND sent)"
    await land_and_wait_disarmed(client, mav)
    print(f"[PASS] c[{run_idx}]: LOITER mid-climb reported FAILED pilot takeover, no LAND sent")


async def run_test_d(client: RelayClient, mav: SitlMavlinkHelper) -> None:
    await land_and_wait_disarmed(client, mav)
    mav.set_mode_custom(COPTER_MODE_GUIDED)
    await client.wait_telemetry(lambda t: t.get("flight_mode") in ("GUIDED", "OFFBOARD"), timeout=10.0, desc="GUIDED mode")
    _, arm_ev = await client.send_command("arm", timeout=20.0)
    assert arm_ev[-1]["stage"] == "ACCEPTED", f"d ARM failed: {arm_ev}"
    await client.wait_telemetry(lambda t: t.get("armed_state") == "ARMED", timeout=10.0, desc="ARMED")

    # Command 95m takeoff: climbs >2.5 m/s so cannot reach 90% (85.5m) within 25s Stage 2 deadline
    _, to_ev = await client.send_command("takeoff", params={"altitude_m": 95.0}, timeout=55.0)
    last = to_ev[-1]
    assert last["stage"] == "FAILED", f"d expected FAILED on climb timeout, got: {to_ev}"
    assert "90%" in (last.get("reason") or "") or "deadline" in (last.get("reason") or "").lower(), f"d unexpected reason: {to_ev}"
    await client.wait_telemetry(lambda t: t.get("flight_mode") == "LAND" or t.get("armed_state") == "DISARMED", timeout=15.0, desc="auto-LAND triggered")
    await land_and_wait_disarmed(client, mav)
    print("[PASS] d: climb timeout without mode change triggered LAND")


async def run_test_e(client: RelayClient, mav: SitlMavlinkHelper) -> None:
    for preempt_action, expected_modes in (("land", ("LAND",)), ("rtl", ("RETURN_TO_LAUNCH", "RTL"))):
        await land_and_wait_disarmed(client, mav)
        mav.set_mode_custom(COPTER_MODE_GUIDED)
        await client.wait_telemetry(lambda t: t.get("flight_mode") in ("GUIDED", "OFFBOARD"), timeout=10.0, desc="GUIDED mode")
        _, arm_ev = await client.send_command("arm", timeout=20.0)
        assert arm_ev[-1]["stage"] == "ACCEPTED", f"e({preempt_action}) ARM failed: {arm_ev}"
        await client.wait_telemetry(lambda t: t.get("armed_state") == "ARMED", timeout=10.0, desc="ARMED")

        to_task = client.start_command("takeoff", params={"altitude_m": 15.0})
        await client.wait_telemetry(lambda t: (t.get("altitude") or 0.0) >= 0.5, timeout=15.0, desc="mid-climb >=0.5m")

        _, p_ev = await client.send_command(preempt_action, timeout=20.0)
        assert p_ev[-1]["stage"] == "ACCEPTED", f"e({preempt_action}) failed: {p_ev}"
        _, to_ev = await asyncio.wait_for(to_task, timeout=20.0)
        assert to_ev[-1]["stage"] == "FAILED", f"e({preempt_action}) takeoff did not fail/supersede: {to_ev}"
        await client.wait_telemetry(
            lambda t: t.get("flight_mode") in expected_modes or t.get("armed_state") == "DISARMED",
            timeout=15.0,
            desc=f"{preempt_action} mode",
        )
    await land_and_wait_disarmed(client, mav)
    print("[PASS] e: LAND and RTL each preempted mid-climb takeoff")


async def run_test_f(client: RelayClient, mav: SitlMavlinkHelper) -> None:
    await land_and_wait_disarmed(client, mav)
    t0 = time.monotonic()
    mav.set_param("SIM_GPS1_ENABLE", 0.0)
    try:
        await client.wait_telemetry(
            lambda t: t.get("gps_valid") is False and t.get("local_pos_valid") is False,
            timeout=60.0,
            desc="gps_valid=False and local_pos_valid=False",
        )
        print(f"[INFO] f: gps_valid=False and local_pos_valid=False after {time.monotonic() - t0:.1f}s")

        mav.set_mode_custom(2)  # ArduCopter ALT_HOLD
        await client.wait_telemetry(
            lambda t: t.get("flight_mode") in ("ALT_HOLD", "ALTCTL"),
            timeout=10.0,
            desc="ALT_HOLD mode",
        )
        _, arm_ev = await client.send_command("arm", timeout=20.0)
        assert arm_ev[-1]["stage"] == "ACCEPTED", f"f ARM failed: {arm_ev}"
        await client.wait_telemetry(lambda t: t.get("armed_state") == "ARMED", timeout=10.0, desc="ARMED")

        _, to_ev = await client.send_command("takeoff", params={"altitude_m": 2.0}, timeout=20.0)
        last = to_ev[-1]
        if last["stage"] == "ACCEPTED":
            tel_snapshot = dict(client.latest_telemetry)
            await client.send_command("land", timeout=30.0)
            raise AssertionError(f"f FAILED: takeoff accepted without GPS/local_pos; telemetry={tel_snapshot}")
        assert last["stage"] in ("REJECTED", "FAILED"), f"f expected REJECTED/FAILED, got: {to_ev}"
        reason = last.get("reason") or ""
        assert "neither a fresh 3d gps fix nor" in reason.lower(), f"f unexpected rejection reason: {to_ev}"
        tel = client.latest_telemetry
        assert tel.get("landed_state") == "ON_GROUND" or (tel.get("altitude") or 0.0) < 0.25, (
            f"f expected drone on ground, telemetry={tel}"
        )
        print(f"[PASS] f: GPS-disabled takeoff rejected ({last['stage']}: {reason})")
    finally:
        mav.set_param("SIM_GPS1_ENABLE", 1.0)
        await land_and_wait_disarmed(client, mav)
        await client.wait_telemetry(lambda t: t.get("gps_valid") is True, timeout=30.0, desc="gps_valid=True restored")


async def async_main(args) -> int:
    mav = SitlMavlinkHelper(args.mavlink)
    ws_url = f"ws://{args.ws_host}:{args.ws_port}"
    async with RelayClient(ws_url, target_id=args.drone_id) as client:
        for i in range(1, args.repeats + 1):
            await run_test_a(client, mav, i)
        for i in range(1, args.repeats + 1):
            await run_test_b(client, mav, i)
        for i in range(1, args.repeats + 1):
            await run_test_c(client, mav, i)
        await run_test_d(client, mav)
        await run_test_e(client, mav)
        await run_test_f(client, mav)
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(description="ArduPilot SITL takeoff verification via Relay WS + pymavlink")
    parser.add_argument("--ws-host", default="127.0.0.1")
    parser.add_argument("--ws-port", type=int, default=8080)
    parser.add_argument("--mavlink", default="tcp:127.0.0.1:5763")
    parser.add_argument("--drone-id", default="drone1")
    parser.add_argument("--repeats", type=int, default=5)
    args = parser.parse_args()
    return asyncio.run(async_main(args))


if __name__ == "__main__":
    sys.exit(main())
