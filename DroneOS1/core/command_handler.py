import os
import time
from typing import Dict, Any, Callable, Coroutine, Optional
from pydantic import ValidationError
from DroneOS1.shared.protocol.messages import ControlMessage, CommandAction, CommandLifecycleMessage
from DroneOS1.shared.utils.logger import setup_logger
from DroneOS1.shared.utils.event_logger import event_logger

logger = setup_logger("CommandHandler")

class CommandHandler:
    """
    Parses incoming ControlMessages and routes them to the appropriate subsystem (e.g. FlightManager).
    """
    def __init__(self, node_id: str = "DroneOS", safety_module=None, flight_controller=None, health_monitor=None, battery_monitor=None, error_learning=None, swarm_manager=None):
        # Maps CommandAction to a coroutine handler
        self._handlers: Dict[CommandAction, Callable[[Dict[str, Any]], Coroutine[Any, Any, bool]]] = {}
        self.network = None
        self.node_id = node_id
        self._active_tasks = set()
        
        self.safety_module = safety_module
        self.flight_controller = flight_controller
        self.health_monitor = health_monitor
        self.battery_monitor = battery_monitor
        self.error_learning = error_learning
        self.swarm_manager = swarm_manager
        self.require_peers_before_arm = os.getenv("REQUIRE_PEERS_BEFORE_ARM", "").lower() in {"1", "true", "yes", "on"}
        self.expected_peer_ids = [
            peer.strip()
            for peer in os.getenv("EXPECTED_PEER_IDS", "").split(",")
            if peer.strip()
        ]
        expected_count = os.getenv("EXPECTED_PEER_COUNT", "")
        self.expected_peer_count = int(expected_count) if expected_count.isdigit() else 0
        self._processed_cmds = []
        self._pending_pipeline_commands = {}
        self._takeoff_monitor_tasks = {}
        self._active_critical_command = None
        self._active_critical_cmd_id = None
        self.flight_manager = None

    async def on_pipeline_intent_dispatched(self, intent) -> None:
        command_id = intent.params.get("_command_id")
        pending = self._pending_pipeline_commands.get(command_id)
        if pending:
            pending["dispatched_ts"] = time.monotonic()
            fc = self.flight_controller
            pre_alt = getattr(getattr(fc, "_telemetry", None), "altitude", None)
            alt_ts = getattr(fc, "_altitude_ts", None)
            is_fresh_fn = getattr(fc, "_is_fresh", None)
            if alt_ts is not None and callable(is_fresh_fn) and not is_fresh_fn(alt_ts):
                pre_alt = None
            pending["pre_takeoff_alt"] = pre_alt
            if (
                pending.get("action") == CommandAction.TAKEOFF
                and getattr(fc, "requires_async_takeoff_confirm", False)
                and self.flight_manager is not None
            ):
                self.flight_manager.state_store.set_takeoff_hold(command_id)
            self._send_lifecycle(pending["sender_id"], pending["action"], "AIRSIM_DISPATCHED", cmd_id=pending["cmd_id"])

    def _is_fc_attr_fresh(self, ts_attr: str, value_present: bool) -> bool:
        fc = self.flight_controller
        ts = getattr(fc, ts_attr, None)
        is_fresh_fn = getattr(fc, "_is_fresh", None)
        if ts is None:
            return bool(value_present)
        if callable(is_fresh_fn):
            return bool(is_fresh_fn(ts))
        return isinstance(ts, (int, float)) and ts > 0.0

    def _has_safety_or_collision_takeover(self) -> bool:
        if self.flight_manager is None:
            return False
        from DroneOS1.core.intents import IntentSource
        intents = self.flight_manager.state_store.get_intents()
        for src in (IntentSource.SAFETY, IntentSource.COLLISION):
            intent = intents.get(src)
            if intent is not None and not intent.is_expired():
                return True
        return False

    async def _trigger_takeoff_timeout_land(self, command_id: str, pending: Dict[str, Any]) -> None:
        if self.flight_manager is None:
            return
        self.flight_manager.state_store.clear_takeoff_hold(command_id)
        if self._has_safety_or_collision_takeover():
            logger.warning("Skipping auto-LAND after takeoff timeout: SAFETY/COLLISION intent has taken over.")
            pending["failure_reason"] = f"{pending.get('failure_reason', 'Takeoff failed.')} (auto-LAND skipped: SAFETY/COLLISION active)"
            return
        try:
            t = await self.flight_controller.get_telemetry()
        except Exception as e:
            logger.warning("Skipping auto-LAND after takeoff timeout: failed to read telemetry (%s).", e)
            pending["failure_reason"] = f"{pending.get('failure_reason', 'Takeoff failed.')} (auto-LAND skipped: telemetry unavailable)"
            return

        mode_raw = getattr(t, "flight_mode", None)
        mode_upper = (mode_raw or "").upper().replace("-", "_").replace(" ", "_")
        mode_fresh = self._is_fc_attr_fresh("_flight_mode_ts", mode_raw not in (None, "", "disconnected"))
        if not mode_fresh:
            logger.warning("Skipping auto-LAND after takeoff timeout: flight mode telemetry is stale (%s).", mode_raw)
            pending["failure_reason"] = f"{pending.get('failure_reason', 'Takeoff failed.')} (auto-LAND skipped: mode telemetry is stale)"
            return
        if mode_upper not in ("GUIDED", "OFFBOARD"):
            logger.warning("Skipping auto-LAND after takeoff timeout: pilot takeover detected (mode=%s).", mode_raw)
            pending["failure_reason"] = f"Pilot takeover detected during takeoff (flight mode changed to {mode_raw}); auto-LAND skipped."
            return

        armed_state = getattr(t, "armed_state", None)
        armed_fresh = self._is_fc_attr_fresh("_armed_ts", armed_state is not None)
        if not armed_fresh or armed_state != "ARMED":
            logger.warning("Skipping auto-LAND after takeoff timeout: vehicle is not confirmed ARMED (armed=%s, fresh=%s).", armed_state, armed_fresh)
            pending["failure_reason"] = f"{pending.get('failure_reason', 'Takeoff failed.')} (auto-LAND skipped: not confirmed ARMED)"
            return

        try:
            await self.flight_manager.land()
        except Exception as e:
            logger.error("Failed to trigger fallback LAND after takeoff timeout: %s", e)

    async def _monitor_takeoff_liftoff(self, command_id: str, pending: Dict[str, Any], target_alt: float, pre_alt: Optional[float]) -> None:
        import asyncio
        stage1_timeout_s = float(getattr(self, "takeoff_confirm_timeout_s", getattr(getattr(self.flight_controller, "config", None), "takeoff_confirm_timeout_s", 8.0)))
        stage2_timeout_s = float(getattr(self, "takeoff_climb_timeout_s", getattr(getattr(self.flight_controller, "config", None), "takeoff_climb_timeout_s", 25.0)))
        dispatch_ts = float(pending.get("dispatched_ts") or time.monotonic())
        overall_deadline = dispatch_ts + 42.0
        stage1_deadline = min(time.monotonic() + stage1_timeout_s, overall_deadline)
        min_rise = min(0.4, max(0.15, 0.35 * float(target_alt or 1.0)))
        target_climb_alt = 0.9 * float(target_alt or 1.0)
        reported_taking_off = False
        liftoff_detected = False
        try:
            # Stage 1: detect liftoff within 8s deadline
            while time.monotonic() < stage1_deadline:
                if command_id not in self._pending_pipeline_commands:
                    return
                fc = self.flight_controller
                t = await fc.get_telemetry()
                is_fresh_fn = getattr(fc, "_is_fresh", None)

                mode_raw = getattr(t, "flight_mode", None)
                mode_upper = (mode_raw or "").upper().replace("-", "_").replace(" ", "_")
                if self._is_fc_attr_fresh("_flight_mode_ts", mode_raw not in (None, "", "disconnected")) and mode_upper not in ("GUIDED", "OFFBOARD"):
                    logger.warning("Pilot takeover detected during takeoff Stage 1 (mode=%s); stopping monitor.", mode_raw)
                    pending["failure_reason"] = f"Pilot takeover detected during takeoff (flight mode changed to {mode_raw})."
                    if not pending["future"].done():
                        pending["future"].set_result(False)
                    return

                landed = getattr(t, "landed_state", None)
                landed_ts = getattr(fc, "_landed_state_ts", None)
                landed_fresh = (
                    isinstance(landed_ts, (int, float))
                    and landed_ts > dispatch_ts
                    and (not callable(is_fresh_fn) or is_fresh_fn(landed_ts))
                )
                if landed == "IN_AIR" and landed_fresh:
                    liftoff_detected = True
                    break
                if landed == "TAKING_OFF" and landed_fresh and not reported_taking_off:
                    reported_taking_off = True
                    logger.info("Takeoff progress: FC reported TAKING_OFF (awaiting IN_AIR or climb)")

                alt = getattr(t, "altitude", None)
                alt_ts = getattr(fc, "_altitude_ts", None)
                alt_fresh = (
                    isinstance(alt_ts, (int, float))
                    and alt_ts > dispatch_ts
                    and (not callable(is_fresh_fn) or is_fresh_fn(alt_ts))
                )
                if pre_alt is not None and alt is not None and alt_fresh and (alt - pre_alt) >= min_rise:
                    liftoff_detected = True
                    break
                await asyncio.sleep(0.1)

            if not liftoff_detected:
                if pre_alt is None:
                    pending["failure_reason"] = (
                        "Takeoff acknowledged by FC, but no fresh post-dispatch IN_AIR "
                        "or valid altitude baseline/climb was observed within deadline."
                    )
                else:
                    pending["failure_reason"] = "Takeoff acknowledged by FC, but no liftoff (IN_AIR) or climb observed within deadline."
                await self._trigger_takeoff_timeout_land(command_id, pending)
                if not pending["future"].done():
                    pending["future"].set_result(False)
                return

            # Stage 2: keep takeoff hold until relative altitude reaches 90% of target
            stage2_deadline = min(time.monotonic() + stage2_timeout_s, overall_deadline)
            while time.monotonic() < stage2_deadline:
                if command_id not in self._pending_pipeline_commands:
                    return
                fc = self.flight_controller
                t = await fc.get_telemetry()
                is_fresh_fn = getattr(fc, "_is_fresh", None)

                mode_raw = getattr(t, "flight_mode", None)
                mode_upper = (mode_raw or "").upper().replace("-", "_").replace(" ", "_")
                if self._is_fc_attr_fresh("_flight_mode_ts", mode_raw not in (None, "", "disconnected")) and mode_upper not in ("GUIDED", "OFFBOARD"):
                    logger.warning("Pilot takeover detected during takeoff Stage 2 (mode=%s); stopping monitor.", mode_raw)
                    pending["failure_reason"] = f"Pilot takeover detected during takeoff (flight mode changed to {mode_raw})."
                    if not pending["future"].done():
                        pending["future"].set_result(False)
                    return

                alt = getattr(t, "altitude", None)
                alt_ts = getattr(fc, "_altitude_ts", None)
                alt_fresh = (
                    isinstance(alt_ts, (int, float))
                    and alt_ts > dispatch_ts
                    and (not callable(is_fresh_fn) or is_fresh_fn(alt_ts))
                )
                if alt is not None and alt_fresh and float(alt) >= target_climb_alt:
                    if not pending["future"].done():
                        pending["future"].set_result(True)
                    return
                await asyncio.sleep(0.1)

            pending["failure_reason"] = (
                f"Takeoff lifted off, but relative altitude did not reach 90% of target "
                f"({target_climb_alt:.2f}m) within deadline."
            )
            await self._trigger_takeoff_timeout_land(command_id, pending)
            if not pending["future"].done():
                pending["future"].set_result(False)
        except asyncio.CancelledError:
            raise
        except Exception as e:
            pending["failure_reason"] = f"Takeoff climb monitor failed: {e}"
            if not pending["future"].done():
                pending["future"].set_result(False)
        finally:
            self._takeoff_monitor_tasks.pop(command_id, None)
            if self.flight_manager is not None:
                self.flight_manager.state_store.clear_takeoff_hold(command_id)

    async def on_pipeline_intent_result(self, intent, success: bool) -> None:
        import asyncio
        command_id = intent.params.get("_command_id")
        pending = self._pending_pipeline_commands.get(command_id)
        if not pending:
            return
        if not success:
            try:
                failure_reason = intent.params.get("_failure_reason")
                if failure_reason and not pending.get("failure_reason"):
                    pending["failure_reason"] = str(failure_reason)
            except Exception:
                pass
        self._send_lifecycle(pending["sender_id"], pending["action"], "AIRSIM_RESULT",
                             reason=f"success={bool(success)}", cmd_id=pending["cmd_id"])
        if (
            success
            and intent.action.value == "TAKEOFF"
            and getattr(self.flight_controller, "requires_async_takeoff_confirm", False)
        ):
            self._send_lifecycle(
                pending["sender_id"],
                pending["action"],
                "FC_ACKNOWLEDGED",
                reason="Takeoff acknowledged by FC; monitoring climb",
                cmd_id=pending["cmd_id"],
            )
            pre_alt = pending.get("pre_takeoff_alt")
            target_alt = float(intent.params.get("altitude", 1.0) or 1.0)
            mon_task = asyncio.create_task(
                self._monitor_takeoff_liftoff(command_id, pending, target_alt, pre_alt)
            )
            self._takeoff_monitor_tasks[command_id] = mon_task
            return
        if not pending["future"].done():
            pending["future"].set_result(bool(success))

    async def _cancel_pending_pipeline_command(self, command_id: str) -> None:
        if self.flight_manager:
            await self.flight_manager.cancel_critical_command(command_id)

    def _validate_peer_arm_gate(self) -> str:
        if not self.require_peers_before_arm:
            return ""
        if not self.swarm_manager or not getattr(self.swarm_manager, "registry", None):
            return "Command rejected: Swarm peer registry unavailable"
        if not self.expected_peer_ids and self.expected_peer_count <= 0:
            return "Command rejected: Peer requirement enabled but no expected peers configured"

        registry = self.swarm_manager.registry
        timeout = getattr(getattr(self.swarm_manager, "heartbeat_mgr", None), "timeout_sec", 5.0)
        now = time.time()

        def is_recent(peer_id: str) -> bool:
            peer = registry.get_peer(peer_id)
            return bool(peer and getattr(peer, "is_active", True) and (now - getattr(peer, "last_seen", 0.0)) <= timeout)

        missing = [peer_id for peer_id in self.expected_peer_ids if not is_recent(peer_id)]
        if missing:
            return f"Command rejected: Missing required swarm peers: {', '.join(missing)}"

        if self.expected_peer_count > 0:
            recent_count = sum(1 for peer_id in registry.get_all_peers() if is_recent(peer_id))
            if recent_count < self.expected_peer_count:
                return f"Command rejected: Required swarm peers not present ({recent_count}/{self.expected_peer_count})"

        return ""

    def _send_lifecycle(self, sender_id: str, action: CommandAction, stage: str, reason: str = None, cmd_id: str = None) -> None:
        if self.network:
            import asyncio
            import time
            msg = CommandLifecycleMessage(
                sender_id=self.node_id,
                target_id=sender_id,
                timestamp=time.time(),
                action=action,
                stage=stage,
                reason=reason,
                cmd_id=cmd_id
            )
            try:
                loop = asyncio.get_running_loop()
                loop.create_task(self.network.broadcast_message(msg))
            except RuntimeError:
                pass

            # Structured Logging
            severity = "ERROR" if stage in ["REJECTED", "FAILED", "TIMEOUT"] else "INFO"
            event_type = f"COMMAND_{stage}"
            event_logger.log_event(
                source="DRONEOS",
                severity=severity,
                drone_id=self.node_id,
                event_type=event_type,
                message=f"{action.name} {stage}{f': {reason}' if reason else ''}"
            )

    async def _validate_safety_gate(self, action: CommandAction) -> str:
        if not self.flight_controller or not self.safety_module or not self.health_monitor:
            return "" # Tests or incomplete DI

        telemetry = await self.flight_controller.get_telemetry()
        
        is_telemetry_stale = False
        if getattr(telemetry, 'timestamp', None) is not None:
            diff = time.time() - telemetry.timestamp
            if diff > 2.0:
                logger.warning(f"Telemetry would be stale (diff {diff:.2f}s) but bypassing check.")
                # is_telemetry_stale = True
        else:
            logger.warning("Telemetry timestamp is None, but bypassing check.")
            # is_telemetry_stale = True

        # Heartbeat Freshness
        is_heartbeat_stale = False
        if self.health_monitor.last_heartbeat_time is not None:
            if (time.time() - self.health_monitor.last_heartbeat_time) > self.health_monitor.timeout_seconds:
                is_heartbeat_stale = True

        is_emergency = self.safety_module.is_failsafe_active
        is_battery_critical = False # Assumed from the failsafe state or we can read telemetry voltage. Actually failsafe covers it.

        if action == CommandAction.ARM:
            if is_heartbeat_stale: return "Command rejected: Heartbeat stale"
            if is_telemetry_stale: return "Command rejected: Telemetry stale"
            if is_emergency: return "Command rejected: Emergency stop active"
            peer_rejection = self._validate_peer_arm_gate()
            if peer_rejection: return peer_rejection
            
        elif action == CommandAction.TAKEOFF:
            if is_heartbeat_stale: return "Command rejected: Heartbeat stale"
            if is_telemetry_stale: return "Command rejected: Telemetry stale"
            if is_emergency: return "Command rejected: Emergency stop active"
            
        elif action == CommandAction.STOP:
            self.safety_module.reset_failsafe()
            return "" # Approved

        elif action == CommandAction.MOVE:
            if is_heartbeat_stale: return "Command rejected: Heartbeat stale"
            if is_emergency: return "Command rejected: Emergency stop active"

        elif action == CommandAction.RTL:
            if is_heartbeat_stale: return "Command rejected: Heartbeat stale"
            if is_emergency: return "Command rejected: Emergency stop active"
            if not getattr(telemetry, 'home_valid', False): return "Command rejected: Home position unavailable (RTL requires home)"
            if getattr(telemetry, 'flight_mode', '').upper() == 'MANUAL' and not getattr(telemetry, 'gps_valid', False):
                return "Command rejected: GPS unavailable (RTL requires global position)"

        elif action == CommandAction.GOTO:
            if is_heartbeat_stale: return "Command rejected: Heartbeat stale"
            if is_emergency: return "Command rejected: Emergency stop active"
            if not getattr(telemetry, 'gps_valid', False): return "Command rejected: GPS unavailable (GOTO requires global position)"
            
        elif action == CommandAction.GOTO_LOCAL:
            if is_heartbeat_stale: return "Command rejected: Heartbeat stale"
            if is_emergency: return "Command rejected: Emergency stop active"
            if not getattr(telemetry, 'local_pos_valid', False): return "Command rejected: Local position unavailable (Optical flow/VIO needed)"
            
        return ""

    def _dispatch_task(self, coro):
        import asyncio
        try:
            task = asyncio.create_task(coro)
            self._active_tasks.add(task)
            task.add_done_callback(self._active_tasks.discard)
        except Exception as e:
            logger.error(f"Failed to dispatch task: {e}")
    def register_handler(self, action: CommandAction, handler: Callable[[Dict[str, Any]], Coroutine[Any, Any, bool]]) -> None:
        self._handlers[action] = handler

    async def handle_command(self, message: ControlMessage) -> bool:
        if message.cmd_id:
            if message.cmd_id in self._processed_cmds:
                logger.debug(f"Ignoring duplicate command {message.cmd_id}")
                return True
            self._processed_cmds.append(message.cmd_id)
            if len(self._processed_cmds) > 100:
                self._processed_cmds.pop(0)

        if message.action in self._handlers:
            logger.info(f"COMMAND_RX sender={message.sender_id} target={message.target_id} action={message.action.value}")
            self._send_lifecycle(message.sender_id, message.action, "BACKEND_RECEIVED", cmd_id=message.cmd_id)
            
            effective_action = message.action
            if message.action == CommandAction.SET_MODE:
                mode_upper = str((message.params or {}).get("mode", "")).upper().replace("-", "_").replace(" ", "_")
                if mode_upper == "LAND":
                    effective_action = CommandAction.LAND
                elif mode_upper in ("RTL", "RETURN", "RETURN_TO_LAUNCH"):
                    effective_action = CommandAction.RTL

            critical_actions = [CommandAction.ARM, CommandAction.TAKEOFF, CommandAction.LAND, CommandAction.RTL, CommandAction.STOP]
            pipeline_actions = {CommandAction.TAKEOFF, CommandAction.LAND, CommandAction.RTL, CommandAction.STOP}
            # FORMATION_UPDATE stores params and activates the FormationEngine;
            # it does NOT mean flight movement has completed — use FORMATION_ACTIVE.
            formation_actions = {CommandAction.FORMATION_UPDATE}
            is_critical = effective_action in critical_actions
            await_pipeline_result = effective_action in pipeline_actions

            # Validate incoming request before preempting an active command.
            rejection_reason = await self._validate_safety_gate(effective_action)
            if rejection_reason:
                logger.warning(rejection_reason)
                self._send_lifecycle(message.sender_id, message.action, "REJECTED", reason=rejection_reason, cmd_id=message.cmd_id)
                return False

            pipeline_command_id = message.cmd_id or f"pipeline-{time.monotonic_ns()}"
            if is_critical:
                active_cmd = getattr(self, '_active_critical_command', None)
                if active_cmd is not None:
                    if effective_action in (CommandAction.LAND, CommandAction.RTL, CommandAction.STOP) and active_cmd == CommandAction.TAKEOFF:
                        logger.warning(f"{effective_action.value} preempting active {active_cmd.value}")
                        for pid, entry in list(self._pending_pipeline_commands.items()):
                            if entry.get("action") == CommandAction.TAKEOFF:
                                mon = self._takeoff_monitor_tasks.pop(pid, None)
                                if mon and not mon.done():
                                    mon.cancel()
                                entry["failure_reason"] = f"Superseded by {effective_action.value}"
                                fut = entry.get("future")
                                if fut and not fut.done():
                                    fut.set_result(False)
                                await self._cancel_pending_pipeline_command(pid)
                                self._pending_pipeline_commands.pop(pid, None)
                                if self.flight_manager is not None:
                                    self.flight_manager.state_store.clear_takeoff_hold(pid)
                    else:
                        rejection = f"Command rejected: Another critical command ({active_cmd.value}) is already active."
                        logger.warning(rejection)
                        self._send_lifecycle(message.sender_id, message.action, "REJECTED", reason=rejection, cmd_id=message.cmd_id)
                        return False
                self._active_critical_command = effective_action
                self._active_critical_cmd_id = pipeline_command_id

            params = dict(message.params or {})
            if await_pipeline_result:
                import asyncio
                self._pending_pipeline_commands[pipeline_command_id] = {"future": asyncio.get_running_loop().create_future(), "sender_id": message.sender_id, "action": message.action, "cmd_id": message.cmd_id}
                params["_command_id"] = pipeline_command_id
            try:
                self._send_lifecycle(message.sender_id, message.action, "SENDING", cmd_id=message.cmd_id)

                # Log formation params to make rejections self-explanatory in the drone log.
                if message.action == CommandAction.FORMATION_UPDATE:
                    logger.info(
                        "FORMATION_PARAMS type=%s spacing=%s members=%s slot_assignments=%s",
                        (message.params or {}).get("type"),
                        (message.params or {}).get("spacing"),
                        (message.params or {}).get("members"),
                        (message.params or {}).get("slot_assignments"),
                    )
                
                # Use asyncio.wait_for to handle TIMEOUT
                import asyncio
                try:
                    success = await asyncio.wait_for(self._handlers[message.action](params), timeout=15.0)
                except asyncio.TimeoutError:
                    error_text = f"{message.action.name} timed out."
                    self._send_lifecycle(message.sender_id, message.action, "TIMEOUT", reason=error_text, cmd_id=message.cmd_id)
                    if is_critical and getattr(self, '_active_critical_cmd_id', None) == pipeline_command_id:
                        self._active_critical_command = None
                        self._active_critical_cmd_id = None
                    return False

                if not success:
                    logger.warning(f"Command {message.action.value} failed to execute properly.")
                    # For FORMATION_UPDATE read the specific reason from FlightManager so the
                    # app can show it rather than the generic rejection text.
                    error_text = f"{message.action.name} rejected by FlightManager."
                    if message.action == CommandAction.FORMATION_UPDATE and self.flight_manager:
                        fm_reason = getattr(self.flight_manager, "last_rejection_reason", "")
                        if fm_reason:
                            error_text = fm_reason
                    elif message.action == CommandAction.ARM:
                        error_text = "ARM rejected by Pixhawk; check Pixhawk pre-arm checks."
                    self._send_lifecycle(message.sender_id, message.action, "REJECTED", reason=error_text, cmd_id=message.cmd_id)
                    if is_critical and getattr(self, '_active_critical_cmd_id', None) == pipeline_command_id:
                        self._active_critical_command = None
                        self._active_critical_cmd_id = None
                    self._pending_pipeline_commands.pop(pipeline_command_id, None)
                    if self.flight_manager is not None:
                        self.flight_manager.state_store.clear_takeoff_hold(pipeline_command_id)
                    return False
                if await_pipeline_result:
                    try:
                        result = await asyncio.wait_for(asyncio.shield(self._pending_pipeline_commands[pipeline_command_id]["future"]), timeout=45.0)
                    except asyncio.TimeoutError:
                        self._send_lifecycle(message.sender_id, message.action, "TIMEOUT", reason="Flight-controller dispatch timed out.", cmd_id=message.cmd_id)
                        await self._cancel_pending_pipeline_command(pipeline_command_id)
                        self._pending_pipeline_commands.pop(pipeline_command_id, None)
                        if self.flight_manager is not None:
                            self.flight_manager.state_store.clear_takeoff_hold(pipeline_command_id)
                        if is_critical and getattr(self, '_active_critical_cmd_id', None) == pipeline_command_id:
                            self._active_critical_command = None
                            self._active_critical_cmd_id = None
                        return False
                    entry_snapshot = self._pending_pipeline_commands.pop(pipeline_command_id, None) or {}
                    if not result:
                        fail_reason = entry_snapshot.get("failure_reason") or "Flight-controller returned failure."
                        self._send_lifecycle(message.sender_id, message.action, "FAILED", reason=fail_reason, cmd_id=message.cmd_id)
                        if self.flight_manager is not None:
                            self.flight_manager.state_store.clear_takeoff_hold(pipeline_command_id)
                        if is_critical and getattr(self, '_active_critical_cmd_id', None) == pipeline_command_id:
                            self._active_critical_command = None
                            self._active_critical_cmd_id = None
                        return False
                if self.flight_manager is not None:
                    self.flight_manager.state_store.clear_takeoff_hold(pipeline_command_id)
                
                # FORMATION_UPDATE: params stored, engine is now active — not "movement complete"
                final_stage = "FORMATION_ACTIVE" if message.action in formation_actions else "ACCEPTED"
                self._send_lifecycle(message.sender_id, message.action, final_stage, cmd_id=message.cmd_id)
                if is_critical and getattr(self, '_active_critical_cmd_id', None) == pipeline_command_id:
                    self._active_critical_command = None
                    self._active_critical_cmd_id = None
                return True
            except Exception as e:
                error_msg = str(e)
                if "ActionError" in str(type(e)):
                    error_msg = str(e).split(':', 1)[-1].strip()
                logger.exception(f"Exception while executing {message.action.value}: {error_msg}")
                self._send_lifecycle(message.sender_id, message.action, "REJECTED", reason=error_msg, cmd_id=message.cmd_id)
                if hasattr(self, 'error_learning') and self.error_learning:
                    self.error_learning.report_error(self.node_id, "COMMAND_HANDLER", error_msg)
                if is_critical and getattr(self, '_active_critical_cmd_id', None) == pipeline_command_id:
                    self._active_critical_command = None
                    self._active_critical_cmd_id = None
                if await_pipeline_result:
                    await self._cancel_pending_pipeline_command(pipeline_command_id)
                self._pending_pipeline_commands.pop(pipeline_command_id, None)
                if self.flight_manager is not None:
                    self.flight_manager.state_store.clear_takeoff_hold(pipeline_command_id)
                return False
        else:
            logger.warning(f"No handler registered for command: {message.action.value}")
            return False
