import asyncio
import json
import math
import time
from typing import Optional, Tuple
from DroneOS2.core.interfaces import IFlightController
from DroneOS2.shared.config.models import FlightConfig
from DroneOS2.shared.utils.logger import setup_logger
from DroneOS2.shared.protocol.messages import TelemetryData

logger = setup_logger("PX4Adapter")

try:
    from mavsdk import System
    from mavsdk.offboard import VelocityBodyYawspeed, VelocityNedYaw
except ImportError:
    logger.warning("MAVSDK module not found. Adapter will fail if instantiated without a mock.")
    System = None
    VelocityBodyYawspeed = None
    VelocityNedYaw = None

try:
    from mavsdk.mavlink_direct import MavlinkMessage
except ImportError:
    MavlinkMessage = None
    logger.warning("mavsdk.mavlink_direct not available; mode-only GUIDED transitions will be unavailable.")

class PX4FlightController(IFlightController):
    """
    Implements IFlightController using MAVSDK for PX4 / Real Drone compatibility.
    This replaces AirSim seamlessly because it adheres to the IFlightController interface.
    """
    def __init__(self, vehicle_name: str, config: FlightConfig):
        self.vehicle_name = vehicle_name
        self.config = config
        self.client: Optional['System'] = None
        self._connected = False
        self._gps_info_received = False
        self._telemetry = self._empty_telemetry()
        self._active_tasks = set()
        self._mode_keepalive_task = None
        self._injections = {}  # Store active TEST_INJECT states
        self.requires_async_takeoff_confirm = True
        self._cmd_seq = 0
        self._offboard_active = False
        self._armed_ts = 0.0
        self._flight_mode_ts = 0.0
        self._landed_state_ts = 0.0
        self._altitude_ts = 0.0
        self._fc_target_system: Optional[int] = None
        self._fc_target_component: Optional[int] = None
        self._autopilot_type: Optional[str] = None
        self._fc_vehicle_type: Optional[int] = None
        self._fc_custom_mode: Optional[int] = None
        self._fc_heartbeat_ts = 0.0
        self._fc_identity_ambiguous = False

    _ARDUPILOT_COPTER_MAV_TYPES = frozenset({2, 3, 4, 13, 14, 15, 29})

    @staticmethod
    def _is_fresh(ts: float, max_age_s: float = 3.0) -> bool:
        return ts > 0.0 and (time.monotonic() - ts) <= max_age_s

    def _reset_session_state(self) -> None:
        self._gps_info_received = False
        self._offboard_active = False
        self._armed_ts = 0.0
        self._flight_mode_ts = 0.0
        self._landed_state_ts = 0.0
        self._altitude_ts = 0.0
        self._fc_target_system = None
        self._fc_target_component = None
        self._autopilot_type = None
        self._fc_vehicle_type = None
        self._fc_custom_mode = None
        self._fc_heartbeat_ts = 0.0
        self._fc_identity_ambiguous = False
        self._telemetry = self._empty_telemetry()

    def _get_explicit_target_mavlink_ids(self) -> Optional[Tuple[int, int]]:
        cfg_sys = getattr(self.config, "mavlink_target_system", None)
        cfg_comp = getattr(self.config, "mavlink_target_component", None)
        if isinstance(cfg_sys, int) and not isinstance(cfg_sys, bool) and 1 <= cfg_sys <= 255:
            comp = (
                cfg_comp
                if isinstance(cfg_comp, int) and not isinstance(cfg_comp, bool) and 1 <= cfg_comp <= 255
                else 1
            )
            return (cfg_sys, comp)
        return None

    def _get_sender_mavlink_ids(self) -> Tuple[int, int]:
        client_sysid = getattr(self.client, "_sysid", None) if self.client is not None else None
        client_compid = getattr(self.client, "_compid", None) if self.client is not None else None
        cfg_sysid = getattr(self.config, "mavsdk_sysid", None)
        cfg_compid = getattr(self.config, "mavsdk_compid", None)

        sysid = (
            client_sysid
            if isinstance(client_sysid, int) and not isinstance(client_sysid, bool) and 1 <= client_sysid <= 255
            else (cfg_sysid if isinstance(cfg_sysid, int) and not isinstance(cfg_sysid, bool) and 1 <= cfg_sysid <= 255 else 245)
        )
        compid = (
            client_compid
            if isinstance(client_compid, int) and not isinstance(client_compid, bool) and 1 <= client_compid <= 255
            else (cfg_compid if isinstance(cfg_compid, int) and not isinstance(cfg_compid, bool) and 1 <= cfg_compid <= 255 else 190)
        )
        return (sysid, compid)

    def _resolve_target_mavlink_ids(self) -> Tuple[int, int]:
        explicit = self._get_explicit_target_mavlink_ids()
        if explicit is not None:
            return explicit

        if self._fc_identity_ambiguous:
            raise RuntimeError(
                "Cannot send mode-only GUIDED command: multiple autopilot heartbeats observed on the MAVLink link; "
                "configure mavlink_target_system and mavlink_target_component explicitly."
            )

        if (
            isinstance(self._fc_target_system, int) and 1 <= self._fc_target_system <= 255
            and isinstance(self._fc_target_component, int) and 1 <= self._fc_target_component <= 255
        ):
            return (self._fc_target_system, self._fc_target_component)

        raise RuntimeError(
            "Cannot send mode-only GUIDED command: target autopilot MAVLink system/component ID is unknown "
            "(no FC HEARTBEAT observed and no mavlink_target_system/mavlink_target_component configured)."
        )

    def _validate_arducopter_guided_target(self) -> Tuple[int, int]:
        target_sysid, target_compid = self._resolve_target_mavlink_ids()
        if (
            self._fc_target_system != target_sysid
            or self._fc_target_component != target_compid
            or not self._is_fresh(self._fc_heartbeat_ts)
        ):
            raise RuntimeError(
                f"Cannot send ArduCopter GUIDED command: target FC ({target_sysid}/{target_compid}) HEARTBEAT is missing or stale."
            )
        if self._autopilot_type == "PX4":
            raise RuntimeError(
                "GUIDED is an ArduCopter mode and cannot be sent to a PX4 autopilot; use OFFBOARD for PX4."
            )
        if self._autopilot_type != "ARDUPILOT":
            raise RuntimeError(
                "Cannot send ArduCopter GUIDED command: autopilot firmware is unknown "
                "(verified ArduCopter HEARTBEAT required)."
            )
        if self._fc_vehicle_type not in self._ARDUPILOT_COPTER_MAV_TYPES:
            raise RuntimeError(
                f"Cannot send ArduCopter GUIDED command: unsupported or unknown ArduPilot vehicle type={self._fc_vehicle_type} "
                "(ArduCopter MAV_TYPE required)."
            )
        return (target_sysid, target_compid)

    async def connect(self) -> bool:
        self._reset_session_state()
        if not System:
            logger.error("Cannot connect to PX4: MAVSDK is not installed.")
            return False

        import glob
        import os
        import signal
        import psutil
        import re
        
        def kill_orphaned_mavsdk(target_conn: str) -> bool:
            killed = False
            # If a lifecycle manager pre-spawned a server on a specific port, don't kill it
            managed_port = os.getenv('MAVSDK_SERVER_PORT')
            try:
                for proc in psutil.process_iter(['pid', 'name', 'cmdline']):
                    if proc.info['name'] and 'mavsdk_server' in proc.info['name']:
                        cmdline = proc.info.get('cmdline') or []
                        if managed_port and any(managed_port in arg for arg in cmdline):
                            continue  # skip our own pre-spawned server
                        base_conn = target_conn.rsplit(':', 1)[0] if target_conn.startswith('serial://') else target_conn
                        if cmdline and any(base_conn in arg for arg in cmdline):
                            logger.info(f"Killing orphaned mavsdk_server (PID {proc.info['pid']}) for {target_conn}")
                            proc.kill()
                            killed = True
            except Exception as e:
                logger.warning(f"Failed to kill orphaned MAVSDK server: {e}")
            return killed

        def resolve_connection(conn_str: str) -> Optional[str]:
            if not conn_str.startswith("serial://auto:"):
                return conn_str

            baud = conn_str.split(":")[-1]
            device = None
            
            by_id_paths = sorted(glob.glob("/dev/serial/by-id/*"))
            acm_paths = sorted(glob.glob("/dev/ttyACM*"))
            usb_paths = sorted(glob.glob("/dev/ttyUSB*"))
            ama_paths = sorted(glob.glob("/dev/ttyAMA*"))
            
            # Since each Pi companion computer only has 1 flight controller physically attached,
            # we always grab the first available device, regardless of whether this is "drone1" or "drone4".
            idx = 0
            
            if by_id_paths and len(by_id_paths) > idx:
                device = by_id_paths[idx]
            elif acm_paths and len(acm_paths) > idx:
                device = acm_paths[idx]
            elif usb_paths and len(usb_paths) > idx:
                device = usb_paths[idx]
            elif ama_paths and len(ama_paths) > idx:
                device = ama_paths[idx]
            elif by_id_paths:
                device = by_id_paths[-1] # Fallback
                
            if device:
                return f"serial://{device}:{baud}"

            logger.info("PX4 DEVICE NOT FOUND")
            return None

        def stop_current_mavsdk():
            try:
                stop_server = getattr(self.client, "_stop_mavsdk_server", None)
                if callable(stop_server):
                    stop_server()
            except Exception as e:
                logger.warning(f"Failed to stop MAVSDK server after connection failure: {e}")
            self.client = None

        raw_candidates = getattr(self.config, "px4_connection_candidates", None) or [self.config.px4_connection_string]
        candidates = []
        for raw_conn in raw_candidates:
            conn_str = resolve_connection(raw_conn)
            if conn_str and conn_str not in candidates:
                candidates.append(conn_str)

        if not candidates:
            return False

        for attempt, conn_str in enumerate(candidates, start=1):
            if kill_orphaned_mavsdk(conn_str):
                await asyncio.sleep(2.0)
            # Recreate System to ensure it spawns a fresh mavsdk_server if it previously failed
            sender_sysid, sender_compid = self._get_sender_mavlink_ids()
            try:
                self.client = System(sysid=sender_sysid, compid=sender_compid)
            except TypeError:
                self.client = System()

            logger.info(f"PX4 CONNECTING to {conn_str} ({attempt}/{len(candidates)})")
            try:
                # Wrap connect in a timeout to prevent hanging forever
                await asyncio.wait_for(self.client.connect(system_address=conn_str), timeout=30.0)
                
                async def wait_for_connection():
                    async for state in self.client.core.connection_state():
                        if state.is_connected:
                            return True
                    return False
                
                # Wrap connection state in a timeout as well
                is_connected = await asyncio.wait_for(wait_for_connection(), timeout=45.0)
                if is_connected:
                    logger.info(f"PX4 CONNECTED via {conn_str}")
                    self._connected = True
                    break

                logger.warning(f"PX4 connection state never became connected for {conn_str}.")
            except (asyncio.TimeoutError, Exception) as e:
                logger.warning(f"Connection attempt failed ({type(e).__name__}) for {conn_str}.")
            stop_current_mavsdk()
        else:
            logger.error("PX4 connection failed for all configured serial candidates.")
            return False
        
        # Request required MAVLink telemetry streams safely
        async def safe_set_rate(method_name, rate):
            if hasattr(self.client.telemetry, method_name):
                try:
                    await getattr(self.client.telemetry, method_name)(rate)
                except Exception as e:
                    logger.warning(f"Optional telemetry rate {method_name} failed: {e}")
            else:
                logger.warning(f"Telemetry API {method_name} not supported by this MAVSDK version.")

        await safe_set_rate('set_rate_position', 5.0)
        await safe_set_rate('set_rate_gps_info', 5.0)
        await safe_set_rate('set_rate_battery', 1.0)
        await safe_set_rate('set_rate_attitude_euler', 5.0)
        await safe_set_rate('set_rate_altitude', 5.0)
        await safe_set_rate('set_rate_raw_gps', 2.0)
        logger.info("MAVLink telemetry rate initialization completed.")
        
        # Start background telemetry subscriptions
        t1 = asyncio.create_task(self._subscribe_position())
        t2 = asyncio.create_task(self._subscribe_velocity())
        t3 = asyncio.create_task(self._subscribe_battery())
        t4 = asyncio.create_task(self._subscribe_flight_mode())
        t5 = asyncio.create_task(self._subscribe_gps_info())
        t6 = asyncio.create_task(self._subscribe_armed())
        t7 = asyncio.create_task(self._subscribe_attitude())
        t8 = asyncio.create_task(self._subscribe_health())
        t9 = asyncio.create_task(self._subscribe_status_text())
        t10 = asyncio.create_task(self._subscribe_altitude())
        t11 = asyncio.create_task(self._subscribe_raw_gps())
        t12 = asyncio.create_task(self._subscribe_landed_state())
        t13 = asyncio.create_task(self._subscribe_heartbeat())

        self._active_tasks.update([t1, t2, t3, t4, t5, t6, t7, t8, t9, t10, t11, t12, t13])
        
        return True

    async def disconnect(self) -> None:
        self._connected = False
        self._cmd_seq += 1
        self._stop_mode_keepalive()
        for task in self._active_tasks:
            task.cancel()
        self._active_tasks.clear()
        self._reset_session_state()
        
        if self.client:
            try:
                stop_server = getattr(self.client, "_stop_mavsdk_server", None)
                if callable(stop_server):
                    stop_server()
            except Exception as e:
                logger.warning(f"Failed to stop MAVSDK server on disconnect: {e}")
            self.client = None
            
        logger.info("PX4 DISCONNECTED")

    async def arm(self) -> bool:
        if not self._connected: return False
        try:
            await self.client.action.arm()
            return True
        except Exception as e:
            if "TIMEOUT" in str(e):
                for _ in range(15):
                    t = await self.get_telemetry()
                    if t.armed_state == "ARMED" and self._is_fresh(self._armed_ts):
                        logger.warning("MAVSDK timed out on ARM, but fresh telemetry confirms ARMED (ArduPilot compatibility)")
                        return True
                    await asyncio.sleep(0.1)
                t = await self.get_telemetry()
                raise RuntimeError(
                    f"Pixhawk did not arm: MAVSDK timed out without fresh ARMED telemetry (armed_state={t.armed_state}, fresh={self._is_fresh(self._armed_ts)})"
                )
            if "ActionError" in str(type(e)):
                raise RuntimeError(f"Pixhawk rejected ARM request: {e}; {self._arm_rejection_context()}")
            raise RuntimeError(f"PX4 Arm failed: {e}")

    def _arm_rejection_context(self) -> str:
        t = self._telemetry
        fields = [
            ("status_text", t.status_text),
            ("is_armable", t.is_armable),
            ("health_all_ok", t.health_all_ok),
            ("gps_valid", t.gps_valid),
            ("local_pos_valid", t.local_pos_valid),
            ("global_pos_valid", t.global_pos_valid),
            ("home_valid", t.home_valid),
            ("gyro_calibrated", t.gyro_calibrated),
            ("accel_calibrated", t.accel_calibrated),
            ("mag_calibrated", t.mag_calibrated),
            ("battery_level", t.battery_level),
            ("voltage", t.voltage),
            ("flight_mode", t.flight_mode),
            ("armed_state", t.armed_state),
        ]
        details = ", ".join(
            f"{name}={value}" for name, value in fields if value is not None and value != ""
        )
        return f"last telemetry: {details}" if details else "no telemetry snapshot available"

    async def disarm(self) -> bool:
        if not self._connected: return False
        self._cmd_seq += 1
        try:
            await self.client.action.disarm()
            return True
        except Exception as e:
            if "TIMEOUT" in str(e):
                for _ in range(10):
                    t = await self.get_telemetry()
                    if t.armed_state == "DISARMED" and self._is_fresh(self._armed_ts):
                        logger.warning("MAVSDK timed out on DISARM, but fresh telemetry confirms DISARMED")
                        return True
                    await asyncio.sleep(0.1)
                logger.warning("MAVSDK timed out on DISARM without fresh DISARMED telemetry confirmation")
                return False
            logger.exception(f"PX4 Disarm failed: {e}")
            return False

    async def _is_offboard_running(self) -> Optional[bool]:
        if self._offboard_active:
            return True
        offboard = getattr(self.client, "offboard", None)
        is_active_fn = getattr(offboard, "is_active", None) if offboard is not None else None
        if not callable(is_active_fn):
            return None
        try:
            return bool(await asyncio.wait_for(is_active_fn(), timeout=0.5))
        except Exception:
            return None

    async def _stop_offboard_strict(self) -> None:
        running = await self._is_offboard_running()
        if running is False:
            self._offboard_active = False
            return
        offboard = getattr(self.client, "offboard", None)
        stop_fn = getattr(offboard, "stop", None) if offboard is not None else None
        if not callable(stop_fn):
            raise RuntimeError("Cannot verify Offboard setpoint stream shutdown: offboard.stop() unavailable.")
        try:
            await asyncio.wait_for(stop_fn(), timeout=1.5)
            self._offboard_active = False
        except Exception as e:
            raise RuntimeError(f"Failed to stop Offboard setpoint stream: {e}") from e

    async def takeoff(self, altitude: float = 10.0) -> bool:
        if not self._connected: return False
        max_alt = float(getattr(self.config, "max_altitude", 120.0))
        if not math.isfinite(altitude) or altitude <= 0.0 or altitude > max_alt:
            raise ValueError(f"Invalid takeoff altitude: {altitude} (must be 0 < alt <= {max_alt})")
        self._stop_mode_keepalive()
        seq = self._cmd_seq
        
        telemetry = await self.get_telemetry()
        if not self._is_fresh(self._armed_ts):
            raise RuntimeError("Cannot takeoff: armed_state telemetry is missing or stale.")
        if telemetry.armed_state != "ARMED":
            raise RuntimeError(f"Cannot takeoff: vehicle is not ARMED (armed_state={telemetry.armed_state}).")
        
        if telemetry.gps_valid:
            try:
                mode_upper = (telemetry.flight_mode or "").upper().replace("-", "_").replace(" ", "_")
                if mode_upper not in ("GUIDED", "OFFBOARD", "TAKEOFF", "AUTO_TAKEOFF") or not self._is_fresh(self._flight_mode_ts):
                    await self.set_mode("GUIDED")
                    self._stop_mode_keepalive()
                if seq != self._cmd_seq:
                    logger.warning("Takeoff aborted: superseded before NAV_TAKEOFF")
                    return False
                # Ensure MAVSDK Offboard sender is stopped so zero-velocity setpoints cannot override Guided takeoff.
                await self._stop_offboard_strict()
                await self.client.action.set_takeoff_altitude(altitude)
                if seq != self._cmd_seq:
                    logger.warning("Takeoff aborted: superseded before action.takeoff()")
                    return False
                await self.client.action.takeoff()
                return True
            except Exception as e:
                if "ActionError" in str(type(e)):
                    raise RuntimeError(f"Pixhawk rejected TAKEOFF request: {e}")
                raise RuntimeError(f"PX4 Takeoff failed: {e}")
        elif telemetry.local_pos_valid:
            logger.info("No GPS lock. Using Offboard mode for Optical Flow takeoff.")
            try:
                # Need to use offboard mode to take off without GPS
                # Start offboard with 0 velocity
                await self.client.offboard.set_velocity_body(
                    VelocityBodyYawspeed(0.0, 0.0, 0.0, 0.0)
                )
                await self.client.offboard.start()
                self._offboard_active = True
                
                # Command upward velocity (-Z in NED frame)
                await self.client.offboard.set_velocity_body(
                    VelocityBodyYawspeed(0.0, 0.0, -1.0, 0.0)
                )
                
                # Wait until we reach the requested target altitude
                start_alt = telemetry.altitude if telemetry.altitude is not None else 0.0
                target_alt = start_alt + altitude
                reached_target = False
                
                for _ in range(150): # timeout after 15s
                    if seq != self._cmd_seq:
                        await self._stop_offboard_strict()
                        return False
                    await asyncio.sleep(0.1)
                    current_telemetry = await self.get_telemetry()
                    current_alt = current_telemetry.altitude if current_telemetry.altitude is not None else 0.0
                    if current_alt >= target_alt - 0.2:
                        reached_target = True
                        break
                        
                if not reached_target:
                    try:
                        await self._stop_offboard_strict()
                    except Exception:
                        pass
                    raise RuntimeError("Offboard Optical Flow Takeoff timed out below target altitude.")
                # Hover in place
                await self.client.offboard.set_velocity_body(
                    VelocityBodyYawspeed(0.0, 0.0, 0.0, 0.0)
                )
                return True
            except Exception as e:
                logger.error(f"Offboard takeoff failed: {e}")
                try:
                    await self._stop_offboard_strict()
                except Exception:
                    pass
                raise RuntimeError(f"Offboard Optical Flow Takeoff failed: {e}")
        else:
            raise RuntimeError("Cannot takeoff: Neither GPS nor Local Position (Optical Flow) is valid.")

    async def land(self) -> bool:
        if not self._connected: return False
        self._cmd_seq += 1
        try:
            self._stop_mode_keepalive()
            await self.client.action.land()
            return True
        except Exception as e:
            if "TIMEOUT" in str(e):
                for _ in range(10):
                    t = await self.get_telemetry()
                    mode_upper = (t.flight_mode or "").upper().replace("-", "_").replace(" ", "_")
                    mode_fresh = self._is_fresh(self._flight_mode_ts)
                    armed_fresh = self._is_fresh(self._armed_ts)
                    if mode_upper == "LAND" and mode_fresh:
                        logger.warning("MAVSDK timed out on LAND, but fresh telemetry confirms LAND mode entry (touchdown pending)")
                        return True
                    if t.armed_state == "DISARMED" and armed_fresh:
                        logger.warning("MAVSDK timed out on LAND, but fresh telemetry confirms DISARMED")
                        return True
                    await asyncio.sleep(0.1)
                logger.warning("MAVSDK timed out on LAND without fresh telemetry confirmation")
                return False
            logger.exception(f"PX4 Land failed: {e}")
            return False

    async def rtl(self) -> bool:
        if not self._connected: return False
        if not self._telemetry.home_valid:
            logger.warning("PX4 RTL rejected: Home position invalid")
            return False
        self._cmd_seq += 1
        try:
            self._stop_mode_keepalive()
            current_alt = self._telemetry.altitude if self._telemetry.altitude is not None else 5.0
            safe_rtl_alt = max(5.0, current_alt)
            try:
                await self.client.param.set_param_float("RTL_RETURN_ALT", float(safe_rtl_alt))
                logger.info(f"Set RTL_RETURN_ALT to {safe_rtl_alt}m for safe RTL")
            except Exception as param_err:
                logger.warning(f"Could not set RTL_RETURN_ALT (might not exist in this firmware): {param_err}")
            await self.client.action.return_to_launch()
            return True
        except Exception as e:
            if "ActionError" in str(type(e)):
                raise RuntimeError(f"Pixhawk rejected RTL request: {e}")
            logger.exception(f"PX4 RTL failed: {e}")
            return False

    async def hover(self) -> bool:
        if not self._connected: return False
        self._cmd_seq += 1
        try:
            self._stop_mode_keepalive()
            await self.client.action.hold()
            return True
        except (OSError, RuntimeError) as e:
            logger.exception(f"PX4 Hover failed: {e}")
            return False
            
    async def kill(self) -> bool:
        if not self._connected: return False
        self._cmd_seq += 1
        try:
            await self.client.action.kill()
            return True
        except Exception as e:
            logger.exception(f"PX4 Kill failed: {e}")
            return False

    async def goto_location(self, lat: float, lon: float, alt: float, yaw: float = 0.0) -> bool:
        if not self._connected: return False
        try:
            self._stop_mode_keepalive()
            home_abs_alt = None
            async def _read_home_alt():
                async for terrain_info in self.client.telemetry.home():
                    return terrain_info.absolute_altitude_m
                return None
            home_abs_alt = await asyncio.wait_for(_read_home_alt(), timeout=2.0)
            if home_abs_alt is None or not math.isfinite(home_abs_alt):
                logger.warning("PX4 Goto aborted: invalid home altitude (%s)", home_abs_alt)
                return False
            
            target_abs_alt = home_abs_alt + alt
            logger.info(f"PX4 Goto: lat={lat}, lon={lon}, rel_alt={alt}, abs_alt={target_abs_alt}")
            await self.client.action.goto_location(lat, lon, target_abs_alt, yaw)
            return True
        except Exception as e:
            logger.exception(f"PX4 Goto Location failed: {e}")
            return False

    async def goto_local_ned(self, north: float, east: float, down: float, yaw: float = 0.0) -> bool:
        if not self._connected: return False
        try:
            self._stop_mode_keepalive()
            from mavsdk.offboard import PositionNedYaw
            await self.client.offboard.set_position_ned(PositionNedYaw(north, east, down, yaw))
            try:
                await self.client.offboard.start()
                self._offboard_active = True
            except Exception as e:
                logger.debug(f"Offboard start failed or already active: {e}")
            return True
        except Exception as e:
            logger.exception(f"PX4 Goto Local NED failed: {e}")
            return False

    async def move_velocity(self, vx: float, vy: float, vz: float, duration: float, yaw_rate: float = 0.0) -> bool:
        if not self._connected: return False
        self._stop_mode_keepalive()
        
        telemetry = await self.get_telemetry()
        mode_upper = telemetry.flight_mode.upper() if telemetry.flight_mode else ""
        
        has_nav = telemetry.gps_valid or telemetry.local_pos_valid
        use_manual = (not has_nav) or (mode_upper in ["ALTCTL", "MANUAL", "STABILIZED"])

        try:
            if use_manual:
                pitch = max(-1.0, min(1.0, vx / 5.0))
                roll = max(-1.0, min(1.0, vy / 5.0))
                throttle = max(0.0, min(1.0, 0.5 - (vz / 6.0)))
                yaw = max(-1.0, min(1.0, yaw_rate / 90.0))
                
                await self.client.manual_control.set_manual_control_input(pitch, roll, throttle, yaw)
                return True
            else:
                await self.client.offboard.set_velocity_body(
                    VelocityBodyYawspeed(vx, vy, vz, yaw_rate)
                )
                try:
                    await self.client.offboard.start()
                    self._offboard_active = True
                except Exception as e:
                    logger.debug(f"Offboard start failed or already active: {e}")
                return True
        except (OSError, RuntimeError) as e:
            logger.exception(f"PX4 Move failed: {e}")
            return False

    async def move_velocity_ned(self, north: float, east: float, down: float, duration: float, yaw_rate: float = 0.0) -> bool:
        if not self._connected: return False
        self._stop_mode_keepalive()
        
        telemetry = await self.get_telemetry()
        mode_upper = telemetry.flight_mode.upper() if telemetry.flight_mode else ""
        
        has_nav = telemetry.gps_valid or telemetry.local_pos_valid
        use_manual = (not has_nav) or (mode_upper in ["ALTCTL", "MANUAL", "STABILIZED"])

        try:
            if use_manual:
                logger.warning("move_velocity_ned is not supported in manual/stabilized modes without GPS.")
                return False
            else:
                await self.client.offboard.set_velocity_ned(
                    VelocityNedYaw(north, east, down, yaw_rate)
                )
                try:
                    await self.client.offboard.start()
                    self._offboard_active = True
                except Exception as e:
                    logger.debug(f"Offboard start failed or already active: {e}")
                return True
        except (OSError, RuntimeError) as e:
            logger.exception(f"PX4 Move NED failed: {e}")
            return False

    async def stop_movement(self) -> bool:
        if not self._connected: return False
        self._cmd_seq += 1
        try:
            self._stop_mode_keepalive()
            telemetry = await self.get_telemetry()
            mode_upper = telemetry.flight_mode.upper() if telemetry.flight_mode else ""
            has_nav = telemetry.gps_valid or telemetry.local_pos_valid
            use_manual = (not has_nav) or (mode_upper in ["ALTCTL", "MANUAL", "STABILIZED"])
            
            if use_manual:
                await self.client.manual_control.set_manual_control_input(0.0, 0.0, 0.5, 0.0)
            else:
                await self._stop_offboard_strict()
            return True
        except Exception as e:
            logger.error(f"Failed to stop movement cleanly: {e}")
            return False

    async def get_home_position(self) -> Optional[Tuple[float, float, float]]:
        if not self._connected or not self._telemetry.home_valid:
            return None
        try:
            async def _read_home():
                async for terrain_info in self.client.telemetry.home():
                    return (terrain_info.latitude_deg, terrain_info.longitude_deg, terrain_info.absolute_altitude_m)
                return None
            return await asyncio.wait_for(_read_home(), timeout=2.0)
        except Exception as e:
            logger.error(f"Failed to read home position: {e}")
        return None

    def _stop_mode_keepalive(self) -> None:
        task = self._mode_keepalive_task
        if task and not task.done():
            task.cancel()
        self._mode_keepalive_task = None

    def _start_mode_keepalive(self, mode: str) -> None:
        self._stop_mode_keepalive()
        task = asyncio.create_task(self._mode_keepalive_loop(mode))
        self._mode_keepalive_task = task
        self._active_tasks.add(task)
        task.add_done_callback(self._active_tasks.discard)

    async def _mode_keepalive_loop(self, mode: str) -> None:
        while self._connected:
            try:
                if mode == "OFFBOARD":
                    await self.client.offboard.set_velocity_body(
                        VelocityBodyYawspeed(0.0, 0.0, 0.0, 0.0)
                    )
                elif mode == "ALTCTL":
                    await self.client.manual_control.set_manual_control_input(0.0, 0.0, 0.5, 0.0)
                await asyncio.sleep(0.1)
            except asyncio.CancelledError:
                raise
            except Exception as e:
                logger.warning(f"{mode} keepalive stopped: {e}")
                return

    async def set_mode(self, mode: str) -> bool:
        if not self._connected:
            raise RuntimeError("Not connected")
        mode_upper = mode.upper().replace("-", "_").replace(" ", "_")
        expected_modes = set()
        
        try:
            request_ts = time.monotonic()
            if mode_upper in ["RTL", "RETURN", "RETURN_TO_LAUNCH"]:
                self._stop_mode_keepalive()
                await self.client.action.return_to_launch()
                expected_modes = {"RTL", "RETURN", "RETURN_TO_LAUNCH"}
            elif mode_upper == "LAND":
                self._stop_mode_keepalive()
                await self.client.action.land()
                expected_modes = {"LAND"}
            elif mode_upper in ["LOITER", "HOLD", "POSHOLD", "POSITION", "POSCTL"]:
                self._stop_mode_keepalive()
                await self.client.action.hold()
                expected_modes = {"LOITER", "HOLD", "POSHOLD", "POSITION", "POSCTL"}
            elif mode_upper in ["ALTCTL", "ALT_HOLD", "ALTHOLD", "ALTITUDE"]:
                self._stop_mode_keepalive()
                for _ in range(3):
                    await self.client.manual_control.set_manual_control_input(0.0, 0.0, 0.5, 0.0)
                    await asyncio.sleep(0.05)
                await self.client.manual_control.start_altitude_control()
                self._start_mode_keepalive("ALTCTL")
                expected_modes = {"ALTCTL", "ALT_HOLD", "ALTHOLD", "ALTITUDE"}
            elif mode_upper in ["MANUAL", "STABILIZE", "STABILIZED", "ACRO"]:
                raise RuntimeError(
                    f"{mode} cannot currently be set via this interface - MAVSDK's "
                    "installed Action API does not expose a generic custom-mode-set "
                    "call, and this function will not guess a raw mode-encoding "
                    "value on a potentially-armed vehicle. Set this mode via the "
                    "transmitter or GCS directly for now."
                )
            elif mode_upper in ["AUTO", "MISSION"]:
                raise RuntimeError(
                    "AUTO mode requires an uploaded mission and must be started via "
                    "the mission plugin (mission.start_mission()), not set_mode(). "
                    "No mission-start integration exists in set_mode() currently."
                )
            elif mode_upper == "GUIDED":
                self._stop_mode_keepalive()
                target_sysid, target_compid = self._validate_arducopter_guided_target()
                if self._fc_custom_mode == 4 and self._is_fresh(self._fc_heartbeat_ts):
                    await self._stop_offboard_strict()
                    return True
                mavlink_direct = getattr(self.client, "mavlink_direct", None)
                send_msg = getattr(mavlink_direct, "send_message", None) if mavlink_direct is not None else None
                if not callable(send_msg) or MavlinkMessage is None:
                    raise RuntimeError(
                        "GUIDED mode-only switch is unavailable for the installed MAVSDK Python/server pair: "
                        "mavlink_direct.send_message is not available (refusing to start an Offboard velocity stream for ArduCopter GUIDED)."
                    )
                await self._stop_offboard_strict()
                # Recheck target, firmware, and vehicle type after awaited setup steps and before dispatch.
                target_sysid, target_compid = self._validate_arducopter_guided_target()
                sender_sysid, sender_compid = self._get_sender_mavlink_ids()
                request_ts = time.monotonic()
                msg = MavlinkMessage(
                    message_name="COMMAND_LONG",
                    system_id=sender_sysid,
                    component_id=sender_compid,
                    target_system_id=target_sysid,
                    target_component_id=target_compid,
                    fields_json=json.dumps({
                        "command": 176,  # MAV_CMD_DO_SET_MODE
                        "confirmation": 0,
                        "param1": 1.0,   # MAV_MODE_FLAG_CUSTOM_MODE_ENABLED
                        "param2": 4.0,   # ArduCopter GUIDED
                        "param3": 0.0,
                        "param4": 0.0,
                        "param5": 0.0,
                        "param6": 0.0,
                        "param7": 0.0,
                    }),
                )
                try:
                    await send_msg(msg)
                except Exception as send_err:
                    raise RuntimeError(
                        f"GUIDED mode-only switch failed via mavlink_direct: {send_err}"
                    ) from send_err
                expected_modes = {"GUIDED"}
            elif mode_upper == "OFFBOARD":
                # PX4 OFFBOARD requires setpoint priming before starting offboard mode.
                self._stop_mode_keepalive()
                await self.client.offboard.set_velocity_body(
                    VelocityBodyYawspeed(0.0, 0.0, 0.0, 0.0)
                )
                await self.client.offboard.start()
                self._offboard_active = True
                self._start_mode_keepalive("OFFBOARD")
                expected_modes = {"GUIDED", "OFFBOARD"}
            else:
                # Based on audit, MAVSDK-Python action class in this environment
                # does NOT expose set_custom_mode. We cannot fake it.
                raise RuntimeError(f"Mode {mode} is not supported by the current flight-control interface.")
            
            # Verify mode change via bound post-request HEARTBEAT (for ArduCopter GUIDED) or fresh telemetry
            last_seen_mode = None
            last_status_text = None
            for _ in range(30):
                await asyncio.sleep(0.1)
                t = await self.get_telemetry()
                last_seen_mode = t.flight_mode
                last_status_text = getattr(t, "status_text", None)
                if mode_upper == "GUIDED":
                    ambiguous = self._get_explicit_target_mavlink_ids() is None and self._fc_identity_ambiguous
                    if (
                        not ambiguous
                        and self._fc_target_system == target_sysid
                        and self._fc_target_component == target_compid
                        and self._autopilot_type == "ARDUPILOT"
                        and self._fc_vehicle_type in self._ARDUPILOT_COPTER_MAV_TYPES
                        and self._fc_custom_mode == 4
                        and self._is_fresh(self._fc_heartbeat_ts)
                        and self._fc_heartbeat_ts > request_ts
                    ):
                        return True
                else:
                    telemetry_mode = (t.flight_mode or "").upper().replace("-", "_").replace(" ", "_")
                    mode_fresh = self._is_fresh(self._flight_mode_ts) and self._flight_mode_ts > request_ts
                    if telemetry_mode and telemetry_mode in expected_modes and mode_fresh:
                        return True
                    
            raise RuntimeError(
                f"Mode command for {mode} was not confirmed by telemetry within 3 seconds. "
                f"Last telemetry mode={last_seen_mode or 'UNKNOWN'}, expected={sorted(expected_modes)}, "
                f"status_text={last_status_text or 'NONE'}."
            )
            
        except Exception as e:
            if isinstance(e, RuntimeError):
                raise e
            raise RuntimeError(f"PX4 Set Mode failed: {e}")

    def set_test_injection(self, injection_type: str, active: bool):
        self._injections[injection_type] = active
        if active:
            logger.warning(f"TEST INJECTION ACTIVE: {injection_type}")

    async def get_telemetry(self) -> TelemetryData:
        # Create a deep copy of telemetry so we don't permanently corrupt internal state
        import copy
        t = copy.deepcopy(self._telemetry)
        
        # Track which injections are active so UI can explicitly distinguish fake data
        t.active_injections = [k for k, v in self._injections.items() if v]

        # Apply active injections
        if self._injections.get("GPS_LOST"):
            t.gps_valid = False
            t.latitude = None
            t.longitude = None
        if self._injections.get("BATTERY_LOW"):
            t.battery_level = 15.0
        if self._injections.get("BATTERY_CRITICAL"):
            t.battery_level = 5.0
        if self._injections.get("TELEMETRY_STALE"):
            # push timestamp back by 10 seconds to simulate stall
            if t.timestamp:
                t.timestamp -= 10.0
                
        return t

    def _mark_telemetry_fresh(self):
        import time
        self._telemetry.timestamp = time.time()

    async def _subscribe_position(self):
        while self._connected:
            try:
                import math
                async for pos in self.client.telemetry.position():
                    self._mark_telemetry_fresh()
                    has_lat = not math.isnan(pos.latitude_deg)
                    has_lon = not math.isnan(pos.longitude_deg)
                    self._telemetry.latitude = pos.latitude_deg if has_lat else self._telemetry.latitude
                    self._telemetry.longitude = pos.longitude_deg if has_lon else self._telemetry.longitude
                    if not self._gps_info_received and has_lat and has_lon and (pos.latitude_deg != 0.0 or pos.longitude_deg != 0.0):
                        self._telemetry.gps_valid = True
                    if not math.isnan(pos.relative_altitude_m):
                        self._telemetry.altitude = pos.relative_altitude_m
                        self._altitude_ts = time.monotonic()
            except asyncio.CancelledError:
                raise
            except Exception as e:
                logger.error(f"PX4 position subscription failed: {e}")
                self._connected = False
                await asyncio.sleep(2.0)

    async def _subscribe_altitude(self):
        while self._connected:
            try:
                import math
                async for alt in self.client.telemetry.altitude():
                    self._mark_telemetry_fresh()
                    if not math.isnan(alt.altitude_relative_m):
                        self._telemetry.altitude = alt.altitude_relative_m
                        self._altitude_ts = time.monotonic()
            except asyncio.CancelledError:
                raise
            except Exception as e:
                logger.error(f"PX4 altitude subscription failed: {e}")
                self._connected = False
                await asyncio.sleep(2.0)

    async def _subscribe_velocity(self):
        while self._connected:
            try:
                import math
                async for vel in self.client.telemetry.velocity_ned():
                    self._mark_telemetry_fresh()
                    self._telemetry.velocity_x = vel.north_m_s if not math.isnan(vel.north_m_s) else None
                    self._telemetry.velocity_y = vel.east_m_s if not math.isnan(vel.east_m_s) else None
                    self._telemetry.velocity_z = vel.down_m_s if not math.isnan(vel.down_m_s) else None
                    # calculate ground speed
                    if self._telemetry.velocity_x is not None and self._telemetry.velocity_y is not None:
                        self._telemetry.ground_speed = math.sqrt(vel.north_m_s**2 + vel.east_m_s**2)
                    else:
                        self._telemetry.ground_speed = None
            except asyncio.CancelledError:
                raise
            except Exception as e:
                logger.error(f"PX4 velocity_ned subscription failed: {e}")
                self._connected = False
                await asyncio.sleep(2.0)

    async def _subscribe_attitude(self):
        while self._connected:
            try:
                async for attitude in self.client.telemetry.attitude_euler():
                    self._mark_telemetry_fresh()
                    self._telemetry.roll = attitude.roll_deg
                    self._telemetry.pitch = attitude.pitch_deg
                    self._telemetry.yaw = attitude.yaw_deg
                    # normalize yaw to heading (0-360)
                    heading = attitude.yaw_deg
                    if heading < 0:
                        heading += 360.0
                    self._telemetry.heading = heading
            except asyncio.CancelledError:
                raise
            except Exception as e:
                logger.error(f"PX4 attitude_euler subscription failed: {e}")
                self._connected = False
                await asyncio.sleep(2.0)

    async def _subscribe_battery(self):
        while self._connected:
            try:
                import math
                async for battery in self.client.telemetry.battery():
                    self._mark_telemetry_fresh()
                    val = battery.remaining_percent
                    if val < 0 or math.isnan(val):
                        self._telemetry.battery_level = None
                    else:
                        # Some MAVSDK versions report 0-1, others 0-100.
                        pct = val if val > 1.0 else val * 100.0
                        self._telemetry.battery_level = max(0.0, min(100.0, pct))
                    self._telemetry.voltage = battery.voltage_v
            except asyncio.CancelledError:
                raise
            except Exception as e:
                logger.error(f"PX4 battery subscription failed: {e}")
                self._connected = False
                await asyncio.sleep(2.0)

    async def _subscribe_flight_mode(self):
        while self._connected:
            try:
                async for mode in self.client.telemetry.flight_mode():
                    self._mark_telemetry_fresh()
                    self._flight_mode_ts = time.monotonic()
                    self._telemetry.flight_mode = getattr(mode, "name", str(mode))
            except asyncio.CancelledError:
                raise
            except Exception as e:
                logger.error(f"PX4 flight_mode subscription failed: {e}")
                self._connected = False
                await asyncio.sleep(2.0)

    async def _subscribe_heartbeat(self):
        mavlink_direct = getattr(self.client, "mavlink_direct", None)
        msg_stream_fn = getattr(mavlink_direct, "message", None) if mavlink_direct is not None else None
        if not callable(msg_stream_fn):
            return
        sender_sysid, _ = self._get_sender_mavlink_ids()
        while self._connected:
            try:
                async for msg in msg_stream_fn("HEARTBEAT"):
                    sysid = getattr(msg, "system_id", 0)
                    compid = getattr(msg, "component_id", 0)
                    if not (1 <= int(sysid) <= 255 and 1 <= int(compid) <= 255):
                        continue
                    if int(sysid) == sender_sysid:
                        continue
                    try:
                        fields = json.loads(getattr(msg, "fields_json", "{}") or "{}")
                    except (TypeError, ValueError):
                        continue
                    # Ignore GCS (type=6) or invalid autopilot (autopilot=8) heartbeats
                    if fields.get("type") == 6 or fields.get("autopilot") == 8:
                        continue
                    sys_int = int(sysid)
                    comp_int = int(compid)
                    explicit = self._get_explicit_target_mavlink_ids()
                    if explicit is not None:
                        if (sys_int, comp_int) != explicit:
                            continue
                        self._fc_target_system = sys_int
                        self._fc_target_component = comp_int
                    else:
                        if self._fc_target_system is None:
                            self._fc_target_system = sys_int
                            self._fc_target_component = comp_int
                        elif (sys_int, comp_int) != (self._fc_target_system, self._fc_target_component):
                            self._fc_identity_ambiguous = True
                            continue
                    autopilot = fields.get("autopilot")
                    if autopilot == 3:
                        self._autopilot_type = "ARDUPILOT"
                    elif autopilot == 12:
                        self._autopilot_type = "PX4"
                    else:
                        self._autopilot_type = None
                    veh_type = fields.get("type")
                    self._fc_vehicle_type = veh_type if isinstance(veh_type, int) and not isinstance(veh_type, bool) else None
                    custom_mode = fields.get("custom_mode")
                    self._fc_custom_mode = custom_mode if isinstance(custom_mode, int) and not isinstance(custom_mode, bool) else None
                    self._fc_heartbeat_ts = time.monotonic()
            except asyncio.CancelledError:
                raise
            except Exception as e:
                logger.debug(f"PX4 mavlink_direct HEARTBEAT subscription ended: {e}")
                return

    async def _subscribe_gps_info(self):
        while self._connected:
            try:
                async for gps_info in self.client.telemetry.gps_info():
                    self._mark_telemetry_fresh()
                    self._gps_info_received = True
                    self._telemetry.gps_valid = gps_info.fix_type.name in ["FIX_2D", "FIX_3D", "FIX_DGPS", "RTK_FLOAT", "RTK_FIXED"]
                    num_sat = getattr(gps_info, "num_satellites", None)
                    if isinstance(num_sat, int) and not isinstance(num_sat, bool) and num_sat >= 0:
                        self._telemetry.satellites = num_sat
                    else:
                        self._telemetry.satellites = None
            except asyncio.CancelledError:
                raise
            except Exception as e:
                logger.error(f"PX4 gps_info subscription failed: {e}")
                self._connected = False
                await asyncio.sleep(2.0)

    async def _subscribe_raw_gps(self):
        if not hasattr(self.client.telemetry, "raw_gps"):
            return
        while self._connected:
            try:
                async for raw_gps in self.client.telemetry.raw_gps():
                    self._mark_telemetry_fresh()
                    hdop = getattr(raw_gps, "hdop", None)
                    if hdop is not None:
                        try:
                            hdop_val = float(hdop)
                        except (TypeError, ValueError):
                            hdop_val = None
                        if hdop_val is not None and math.isfinite(hdop_val) and hdop_val > 0.0:
                            self._telemetry.hdop = hdop_val
                        else:
                            self._telemetry.hdop = None
                    else:
                        self._telemetry.hdop = None
            except asyncio.CancelledError:
                raise
            except Exception as e:
                logger.error(f"PX4 raw_gps subscription failed: {e}")
                self._connected = False
                await asyncio.sleep(2.0)

    async def _subscribe_armed(self):
        while self._connected:
            try:
                async for is_armed in self.client.telemetry.armed():
                    self._mark_telemetry_fresh()
                    self._armed_ts = time.monotonic()
                    self._telemetry.armed_state = "ARMED" if is_armed else "DISARMED"
            except asyncio.CancelledError:
                raise
            except Exception as e:
                logger.error(f"PX4 armed subscription failed: {e}")
                self._connected = False
                await asyncio.sleep(2.0)

    async def _subscribe_landed_state(self):
        if not hasattr(self.client.telemetry, "landed_state"):
            return
        while self._connected:
            try:
                async for landed in self.client.telemetry.landed_state():
                    self._mark_telemetry_fresh()
                    self._landed_state_ts = time.monotonic()
                    self._telemetry.landed_state = getattr(landed, "name", str(landed))
            except asyncio.CancelledError:
                raise
            except Exception as e:
                logger.error(f"PX4 landed_state subscription failed: {e}")
                self._connected = False
                await asyncio.sleep(2.0)

    async def _subscribe_health(self):
        while self._connected:
            try:
                async for health in self.client.telemetry.health():
                    self._mark_telemetry_fresh()
                    self._telemetry.health_all_ok = (
                        health.is_gyrometer_calibration_ok and
                        health.is_accelerometer_calibration_ok and
                        health.is_magnetometer_calibration_ok and
                        health.is_local_position_ok and
                        health.is_global_position_ok
                    )
                    self._telemetry.gyro_calibrated = health.is_gyrometer_calibration_ok
                    self._telemetry.accel_calibrated = health.is_accelerometer_calibration_ok
                    self._telemetry.mag_calibrated = health.is_magnetometer_calibration_ok
                    self._telemetry.local_pos_valid = health.is_local_position_ok
                    self._telemetry.global_pos_valid = health.is_global_position_ok
                    self._telemetry.is_armable = health.is_armable
                    self._telemetry.home_valid = health.is_home_position_ok
            except asyncio.CancelledError:
                raise
            except Exception as e:
                logger.error(f"PX4 health subscription failed: {e}")
                self._connected = False
                await asyncio.sleep(2.0)

    async def _subscribe_status_text(self):
        while self._connected:
            try:
                async for status in self.client.telemetry.status_text():
                    self._mark_telemetry_fresh()
                    if status.type.name in ["WARNING", "ERROR", "CRITICAL", "EMERGENCY", "INFO"]:
                        self._telemetry.status_text = status.text
                        if status.type.name in ["WARNING", "ERROR", "CRITICAL", "EMERGENCY"]:
                            logger.warning(f"FC status_text [{status.type.name}]: {status.text}")
            except asyncio.CancelledError:
                raise
            except Exception as e:
                logger.error(f"PX4 status_text subscription failed: {e}")
                self._connected = False
                await asyncio.sleep(2.0)

    def _empty_telemetry(self) -> TelemetryData:
        return TelemetryData(
            battery_level=None, altitude=None, latitude=None, longitude=None,
            velocity_x=None, velocity_y=None, velocity_z=None, flight_mode="disconnected"
        )

    async def get_all_params(self) -> dict:
        if not self._connected: return {}
        try:
            params = await self.client.param.get_all_params()
            res = {}
            for p in params.int_params:
                res[p.name] = p.value
            for p in params.float_params:
                res[p.name] = p.value
            return res
        except Exception as e:
            logger.error(f"Failed to get all parameters: {e}")
            return {}

    async def get_param(self, name: str, param_type: str = "float"):
        if not self._connected: return None
        try:
            if param_type == "int":
                return await self.client.param.get_param_int(name)
            else:
                return await self.client.param.get_param_float(name)
        except Exception as e:
            logger.error(f"Failed to get parameter {name}: {e}")
            return None

    async def set_param(self, name: str, value, param_type: str = "float") -> bool:
        if not self._connected: return False
        try:
            if param_type == "int":
                await self.client.param.set_param_int(name, int(value))
            else:
                await self.client.param.set_param_float(name, float(value))
            return True
        except Exception as e:
            logger.error(f"Failed to set parameter {name}: {e}")
            return False
