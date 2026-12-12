import React, { createContext, useContext, useState, useEffect, useRef } from 'react';
import { MultiWebSocketManager } from '../networking/MultiWebSocketManager';
import { MessageType, CommandAction, ControlMessage, EmergencyMessage, HeartbeatMessage, TestInjectMessage, ParamRequestMessage, TerminalCommandMessage } from '../protocol/messages';
import { evaluateDroneHealth, evaluateTelemetryFreshness } from '../utils/DroneHealth';
import {
  mergeDetections,
  loadPersistedGarbage,
  savePersistedGarbage,
  loadPersistedTombstones,
  savePersistedTombstones,
  reconcileSnapshot,
  isEventCoveredByWatermark,
  selectNextConnectedRelay
} from '../utils/garbage';

const DroneContext = createContext();

export const useDroneContext = () => useContext(DroneContext);

import { BUILT_IN_DEFAULT_WS_URL, isCapacitorPlatform, shouldAutoConnectSimRelays } from '../networking/connection_utils';

export { BUILT_IN_DEFAULT_WS_URL, isCapacitorPlatform, shouldAutoConnectSimRelays };

const GS_ID = "gs_mobile_01";

const safeStorageGet = (key, fallback) => {
  try {
    const val = localStorage.getItem(key);
    return val !== null ? val : fallback;
  } catch (e) {
    console.warn(`Storage access failed for ${key}`, e);
    return fallback;
  }
};

const safeStorageSet = (key, value) => {
  try {
    localStorage.setItem(key, value);
  } catch (e) {
    console.warn(`Storage set failed for ${key}`, e);
  }
};


export const DroneProvider = ({ children }) => {
  const [wsManager, setWsManager] = useState(null);
  const [isConnected, setIsConnected] = useState("DISCONNECTED");
  const [connectionError, setConnectionError] = useState("");

  const [drones, setDrones] = useState({});
  const [selectedDrones, setSelectedDrones] = useState(new Set());
  const [swarmState, setSwarmState] = useState({});

  const [showFirstRunPrompt, setShowFirstRunPrompt] = useState(() => {
    try {
      if (typeof window !== 'undefined' && window.location) {
        const urlWs = new URLSearchParams(window.location.search).get('ws');
        if (urlWs) return false;
      }
      return !safeStorageGet("PhoneOS_WsUrl", null);
    } catch (_) {
      return false;
    }
  });

  const [wsUrl, setWsUrl] = useState(() => {
    try {
      const urlWs = new URLSearchParams(window.location.search).get('ws');
      if (urlWs) return urlWs;
    } catch (_) { }
    return safeStorageGet("PhoneOS_WsUrl", BUILT_IN_DEFAULT_WS_URL);
  });
  const [relayAuthToken, setRelayAuthToken] = useState(() => safeStorageGet("PhoneOS_RelayAuthToken", ""));
  const [testMode, setTestMode] = useState(() => safeStorageGet("PhoneOS_TestMode", "false") === "true");
  const [simMode, setSimMode] = useState(false);
  const [resetCounter, setResetCounter] = useState(0);
  const simHostRef = useRef(null);
  const [indoorMode, setIndoorMode] = useState(() => safeStorageGet("PhoneOS_IndoorMode", "false") === "true");
  const [eventLog, setEventLog] = useState([]);
  const [terminalLog, setTerminalLog] = useState([]);

  const appendTerminalLog = (entry) => {
    setTerminalLog(prev => {
      const next = [...prev, entry];
      return next.length > 200 ? next.slice(next.length - 200) : next;
    });
  };

  const updateWsUrl = (newUrl) => {
    const trimmed = String(newUrl || '').trim();
    if (!trimmed) return;
    const formatted = trimmed.includes('://') ? trimmed : `ws://${trimmed}`;
    setWsUrl(formatted);
    safeStorageSet("PhoneOS_WsUrl", formatted);
    setShowFirstRunPrompt(false);
    if (wsManager) {
      wsManager.addConnection(formatted);
    }
  };

  const dismissFirstRunPrompt = (fallbackUrl = BUILT_IN_DEFAULT_WS_URL) => {
    safeStorageSet("PhoneOS_WsUrl", fallbackUrl);
    setShowFirstRunPrompt(false);
  };

  const connectSimulation = (hostInput = "127.0.0.1") => {
    const raw = String(hostInput || "").trim();
    const stripped = raw.replace(/^wss?:\/\//i, "").split("/")[0];
    const host = (stripped.split(":")[0] || "").trim() || "127.0.0.1";
    simHostRef.current = host;
    setSimMode(true);
    setShowFirstRunPrompt(false);
    const primaryUrl = `ws://${host}:8081`;
    setWsUrl(primaryUrl);
    safeStorageSet("PhoneOS_WsUrl", primaryUrl);
    if (wsManager) {
      [8081, 8082, 8083, 8084].forEach(port => wsManager.addConnection(host, port));
    }
    addLog(`Connecting Simulation relays on ${host}:8081-8084`, "INFO", "PHONEOS", null, "SIM_CONNECT");
  };

  const resetConnections = () => {
    if (wsManager) {
      wsManager.resetConnections();
    }
    simHostRef.current = null;
    setSimMode(false);
    setWsUrl(BUILT_IN_DEFAULT_WS_URL);
    safeStorageSet("PhoneOS_WsUrl", BUILT_IN_DEFAULT_WS_URL);
    setResetCounter(c => c + 1);
    addLog("Connections reset to default", "INFO", "PHONEOS", null, "CONNECTIONS_RESET");
  };

  const getSwarmMLStatus = () => {
    const droneList = Object.values(drones || {});
    if (droneList.length === 0) return { text: "ML: --", color: "var(--text-muted)", okCount: 0, total: 0 };
    let okCount = 0;
    let degradedCount = 0;
    let disabledCount = 0;
    let warmingUpCount = 0;
    let total = droneList.length;
    for (const d of droneList) {
      const ps = d.telemetry?.perception_status?.status || (d.diagnostics?.perception_status?.status);
      if (ps === 'OK') okCount++;
      else if (ps === 'WARMING_UP') warmingUpCount++;
      else if (ps === 'DEGRADED') degradedCount++;
      else if (ps === 'DISABLED') disabledCount++;
    }
    const color = okCount === total && total > 0
      ? "var(--good, #22c55e)"
      : (warmingUpCount > 0 && degradedCount === 0
          ? "var(--warning, #eab308)"
          : (degradedCount > 0 ? "var(--warning, #eab308)" : "var(--danger, #ef4444)"));
    let detail = "";
    if (warmingUpCount > 0) detail = ` (${warmingUpCount} WARMING UP)`;
    else if (degradedCount > 0) detail = ` (${degradedCount} DEGRADED)`;
    else if (disabledCount > 0) detail = ` (${disabledCount} OFF)`;
    return {
      text: `ML: ${okCount}/${total} OK${detail}`,
      color,
      okCount,
      total,
      warmingUpCount,
      degradedCount,
      disabledCount
    };
  };

  // Garbage Detection State
  const [garbage, setGarbage] = useState(() => {
    const loaded = loadPersistedGarbage(typeof window !== 'undefined' ? window.localStorage : null);
    if (Object.keys(loaded).length > 0) return loaded;
    return {};
  });

  const [dismissedGarbageIds, setDismissedGarbageIds] = useState(() => {
    try {
      const stored = safeStorageGet("PhoneOS_DismissedGarbage", null);
      return stored ? new Set(JSON.parse(stored)) : new Set();
    } catch (e) {
      return new Set();
    }
  });

  useEffect(() => {
    savePersistedGarbage(typeof window !== 'undefined' ? window.localStorage : null, garbage);
  }, [garbage]);

  const dismissedGarbageIdsRef = useRef(dismissedGarbageIds);
  const dismissedPositionsRef = useRef((() => {
    try {
      const raw = safeStorageGet("PhoneOS_DismissedGarbagePositions", null);
      const parsed = raw ? JSON.parse(raw) : [];
      return Array.isArray(parsed) ? parsed : [];
    } catch {
      return [];
    }
  })());
  const primaryGfsRelayUrlRef = useRef(null);
  const tombstonesRef = useRef((() => {
    return loadPersistedTombstones(typeof window !== 'undefined' ? window.localStorage : null);
  })());
  const isSnapshotPendingRef = useRef(false);
  const currentSnapshotRequestIdRef = useRef(null);
  const snapshotTimeoutRef = useRef(null);
  const snapshotGfsInstanceIdRef = useRef(null);
  const eventBufferRef = useRef([]);
  const snapshotWatermarkRef = useRef(0);
  const snapshotRevisionRef = useRef(0);
  useEffect(() => {
    dismissedGarbageIdsRef.current = dismissedGarbageIds;
  }, [dismissedGarbageIds]);

  useEffect(() => {
    try {
      safeStorageSet("PhoneOS_DismissedGarbage", JSON.stringify([...dismissedGarbageIds]));
    } catch (e) {
      console.warn("Failed to persist PhoneOS_DismissedGarbage:", e);
    }
  }, [dismissedGarbageIds]);

  const dismissGarbage = (id) => {
    setDismissedGarbageIds(prev => {
      const next = new Set(prev);
      next.add(id);
      return next;
    });
    setGarbage(prev => {
      const target = prev[id];
      if (target && Number.isFinite(Number(target.lat)) && Number.isFinite(Number(target.lon))) {
        const nextPos = [...dismissedPositionsRef.current, { id, lat: Number(target.lat), lon: Number(target.lon) }];
        dismissedPositionsRef.current = nextPos;
        safeStorageSet("PhoneOS_DismissedGarbagePositions", JSON.stringify(nextPos));
      }
      const next = { ...prev };
      delete next[id];
      return next;
    });
    addLog(`Dismissed garbage marker ${id}`, 'INFO', 'PHONEOS', null, 'GARBAGE_DISMISSED');
  };

  const clearGarbage = () => {
    safeStorageSet("PhoneOS_GarbageCleared", "true");
    setGarbage({});
    dismissedPositionsRef.current = [];
    safeStorageSet("PhoneOS_DismissedGarbagePositions", JSON.stringify([]));
    tombstonesRef.current = {};
    savePersistedGarbage(typeof window !== 'undefined' ? window.localStorage : null, {});
    savePersistedTombstones(typeof window !== 'undefined' ? window.localStorage : null, {});
    if (wsManager) {
      wsManager.send({ type: "gfs_clear_request", timestamp: Date.now() });
    }
    addLog(`Cleared all garbage markers`, 'INFO', 'PHONEOS', null, 'GARBAGE_CLEARED');
  };

  // Advanced Test Overrides
  const [testOverrides, setTestOverrides] = useState({});
  const [testSessionLog, setTestSessionLog] = useState([]);

  const setTestOverride = (droneId, key, value) => {
    setTestOverrides(prev => ({
      ...prev,
      [droneId]: {
        ...(prev[droneId] || {}),
        [key]: value
      }
    }));
    logTestEvent(droneId, `Override ${key} = ${value}`);
  };

  const injectFailure = (droneId, injectionType, active = true) => {
    if (!wsManager || isConnected !== "CONNECTED") return;
    wsManager.send(new TestInjectMessage(GS_ID, droneId, injectionType, active));
    logTestEvent(droneId, `Inject Failure: ${injectionType} = ${active}`);
  };

  const clearTestOverrides = (droneId) => {
    setTestOverrides(prev => {
      const next = { ...prev };
      delete next[droneId];
      return next;
    });
    logTestEvent(droneId, `Cleared all test overrides`);
  };

  const logTestEvent = (droneId, message) => {
    setTestSessionLog(prev => [{ time: Date.now(), droneId, message }, ...prev].slice(0, 500));
  };

  const clearTestSessionLog = () => setTestSessionLog([]);

  // Time tracker for stale checks
  const [nowMs, setNowMs] = useState(Date.now());
  useEffect(() => {
    const timer = setInterval(() => setNowMs(Date.now()), 100);
    return () => clearInterval(timer);
  }, []);

  const addLog = (msg, severity = 'INFO', source = 'PHONEOS', droneId = null, event = null) => {
    setEventLog(prev => [{ time: Date.now(), msg, severity, source, droneId, event }, ...prev].slice(0, 100));
  };

  useEffect(() => {
    safeStorageSet("PhoneOS_WsUrl", wsUrl);
    safeStorageSet("PhoneOS_RelayAuthToken", relayAuthToken);
    safeStorageSet("PhoneOS_TestMode", testMode);
    safeStorageSet("PhoneOS_IndoorMode", indoorMode);
  }, [wsUrl, relayAuthToken, testMode, indoorMode]);

  // Drone cleanup task & demo mode
  useEffect(() => {
    const interval = setInterval(() => {
      const now = Date.now();

      if (testMode) {
        setDrones(prev => ({
          ...prev,
          "drone_test_01": {
            id: "drone_test_01", status: "CONNECTED", lastSeen: now,
            telemetry: { armed_state: "DISARMED", flight_mode: "LOITER", battery_level: 85, gps_valid: true, altitude: 0.0, ground_speed: 0.0, satellites: 12, hdop: 0.8, latitude: 37.7749, longitude: -122.4194, heading: 90 },
            commandState: prev["drone_test_01"]?.commandState || { action: null, state: 'IDLE', cmd_id: null },
            missionState: prev["drone_test_01"]?.missionState || { status: 'none', count: 0 }
          },
          "drone_test_02": {
            id: "drone_test_02", status: "CONNECTED", lastSeen: now,
            telemetry: { armed_state: "ARMED", flight_mode: "LOITER", battery_level: 45, gps_valid: true, altitude: 2.5, ground_speed: 1.2, satellites: 14, hdop: 0.7, latitude: 37.7750, longitude: -122.4180, heading: 45 },
            commandState: prev["drone_test_02"]?.commandState || { action: null, state: 'IDLE', cmd_id: null },
            missionState: prev["drone_test_02"]?.missionState || { status: 'running', count: 5 }
          },
          "drone_test_03": {
            id: "drone_test_03", status: "failsafe", lastSeen: now - 3000,
            telemetry: { armed_state: "ARMED", flight_mode: "RTL", battery_level: 15, gps_valid: true, altitude: 15.0, ground_speed: 5.0, satellites: 3, hdop: 3.5, latitude: 37.7740, longitude: -122.4200, heading: 270 },
            commandState: prev["drone_test_03"]?.commandState || { action: null, state: 'IDLE', cmd_id: null },
            missionState: prev["drone_test_03"]?.missionState || { status: 'aborted', count: 3 }
          }
        }));
        if (isConnected !== "CONNECTED") setIsConnected("CONNECTED");
      }

      setDrones(prev => {
        let changed = false;
        const newDrones = { ...prev };
        for (const [id, drone] of Object.entries(newDrones)) {
          if (id.startsWith("drone_test") && testMode) continue;

          const freshness = evaluateTelemetryFreshness(drone);
          const health = evaluateDroneHealth(drone);

          let newStatus = drone.status;
          if (freshness === 'OFFLINE') newStatus = 'OFFLINE';
          else if (freshness === 'STALE') newStatus = 'DEGRADED';
          else if (drone.status === 'OFFLINE' || drone.status === 'DEGRADED') newStatus = 'CONNECTED';

          if (newStatus !== drone.status || health !== drone.healthScore || freshness !== drone.freshness) {
            newDrones[id] = { ...drone, status: newStatus, healthScore: health, freshness };
            changed = true;
            if (newStatus === 'OFFLINE' && drone.status !== 'OFFLINE') addLog(`${id} went OFFLINE (timeout)`, 'WARNING', 'PHONEOS', id, 'CONNECTION_LOST');
          }
        }
        return changed ? newDrones : prev;
      });
    }, 1000);
    return () => clearInterval(interval);
  }, [testMode, isConnected]);

  // Network Initialization
  useEffect(() => {
    const manager = new MultiWebSocketManager(relayAuthToken);

    // Load any previously saved connections
    manager.loadSavedConnections();

    // Add default configured connection for backward compatibility or dev (if no others exist)
    const searchStr = typeof window !== 'undefined' ? window.location.search : '';
    const envObj = typeof import.meta !== 'undefined' ? import.meta.env : {};

    if (simHostRef.current) {
      [8081, 8082, 8083, 8084].forEach(port => manager.addConnection(simHostRef.current, port));
      setSimMode(true);
    } else if (shouldAutoConnectSimRelays(wsUrl, searchStr, envObj)) {
      // Running against sim/dev: auto-connect to 4 drone relays (8081-8084)
      // and enable simMode label (without injecting demo drone_test_01..03)
      [8081, 8082, 8083, 8084].forEach(port => manager.addConnection('127.0.0.1', port));
      setSimMode(true);
    } else if (wsUrl && wsUrl !== BUILT_IN_DEFAULT_WS_URL) {
      // User has configured a custom wsUrl: add that connection (and keep it) even if saved connections exist
      manager.addConnection(wsUrl);
    } else if (Object.keys(manager.connections).length === 0 && wsUrl) {
      manager.addConnection(wsUrl);
    }

    const flushBufferedDetections = (applyWatermark = false) => {
      if (snapshotTimeoutRef.current) {
        clearTimeout(snapshotTimeoutRef.current);
        snapshotTimeoutRef.current = null;
      }
      isSnapshotPendingRef.current = false;
      currentSnapshotRequestIdRef.current = null;
      if (eventBufferRef.current.length === 0) return;
      const buffered = [...eventBufferRef.current];
      eventBufferRef.current = [];
      setGarbage(prev => {
        let current = prev;
        for (const item of buffered) {
          if (applyWatermark && isEventCoveredByWatermark(item.msg, snapshotWatermarkRef.current)) {
            continue;
          }
          current = mergeDetections(
            current,
            item.msg.detections,
            item.droneId,
            item.now,
            dismissedGarbageIdsRef.current,
            item.isSynthetic,
            tombstonesRef.current,
            dismissedPositionsRef.current
          );
        }
        savePersistedGarbage(typeof window !== 'undefined' ? window.localStorage : null, current);
        savePersistedTombstones(typeof window !== 'undefined' ? window.localStorage : null, tombstonesRef.current);
        safeStorageSet("PhoneOS_GarbageCleared", "false");
        return current;
      });
    };

    const requestSnapshotFrom = (targetUrl) => {
      if (!targetUrl) return;
      isSnapshotPendingRef.current = true;
      const reqId = `snap-${Date.now()}-${Math.random().toString(36).substr(2, 6)}`;
      currentSnapshotRequestIdRef.current = reqId;
      if (snapshotTimeoutRef.current) {
        clearTimeout(snapshotTimeoutRef.current);
      }
      snapshotTimeoutRef.current = setTimeout(() => {
        if (isSnapshotPendingRef.current) {
          console.warn("GFS snapshot request timed out after 3000ms; flushing buffered detections");
          flushBufferedDetections(false);
        }
      }, 3000);
      try {
        manager.sendTo(targetUrl, {
          type: "gfs_snapshot_request",
          request_id: reqId,
          timestamp: Date.now()
        });
      } catch (_) { }
    };

    manager.onConnectionChange = (url, status, detail = {}) => {
      const anyConnected = Object.values(manager.connections).some(ws => ws.connected);
      const states = Object.values(manager.connectionStates || {}).map(entry => entry.state);
      const hasAuthFailure = status === "AUTH_FAILED" || states.includes("AUTH_FAILED");
      const hasConnecting = status === "CONNECTING" || states.includes("CONNECTING");
      const nextStatus = anyConnected ? "CONNECTED" : hasAuthFailure ? "AUTH_FAILED" : hasConnecting ? "CONNECTING" : "DISCONNECTED";
      setIsConnected(nextStatus);
      setConnectionError(hasAuthFailure ? (detail.reason || detail.error || "Relay authentication failed") : "");
      if (status === "DISCONNECTED") {
        if (url && url === primaryGfsRelayUrlRef.current) {
          const nextPrimary = selectNextConnectedRelay(manager.connections, url);
          if (nextPrimary) {
            primaryGfsRelayUrlRef.current = nextPrimary;
            requestSnapshotFrom(nextPrimary);
          } else {
            primaryGfsRelayUrlRef.current = null;
            if (isSnapshotPendingRef.current || eventBufferRef.current.length > 0) {
              flushBufferedDetections(false);
            }
          }
        } else if (!anyConnected) {
          if (isSnapshotPendingRef.current || eventBufferRef.current.length > 0) {
            flushBufferedDetections(false);
          }
        }
      }
      if (status === "CONNECTED") {
        if (!primaryGfsRelayUrlRef.current || !manager.connections[primaryGfsRelayUrlRef.current]?.connected) {
          primaryGfsRelayUrlRef.current = url;
        }
        if (!isSnapshotPendingRef.current) {
          requestSnapshotFrom(url);
        }
      }
      addLog(
        `Connection ${url}: ${status}${detail.reason ? ` (${detail.reason})` : ""}`,
        status === "AUTH_FAILED" ? "ERROR" : "INFO",
        "PHONEOS",
        null,
        status === "AUTH_FAILED" ? "RELAY_AUTH_FAILED" : null
      );
    };

    manager.subscribe(MessageType.HEARTBEAT, (msg) => {
      if (msg.sender_id && msg.sender_id.startsWith("drone")) {
        setDrones(prev => {
          const isNew = !prev[msg.sender_id];
          if (isNew) addLog(`${msg.sender_id} CONNECTED`, 'INFO', 'PHONEOS', msg.sender_id, 'DRONE_CONNECTED');
          const now = Date.now();
          return {
            ...prev,
            [msg.sender_id]: {
              ...(prev[msg.sender_id] || {}),
              id: msg.sender_id,
              status: "CONNECTED",
              backendStatus: msg.status === "active" ? "active" : "standby",
              lastSeen: now,
              lastHeartbeat: now,
              connectTime: isNew ? now : (prev[msg.sender_id]?.connectTime || now),
              reconnects: isNew ? 0 : (prev[msg.sender_id]?.reconnects || 0),
              commandState: prev[msg.sender_id]?.commandState || { action: null, state: 'IDLE', cmd_id: null }
            }
          };
        });
      }
    });

    manager.subscribe(MessageType.TELEMETRY, (msg) => {
      if (msg.sender_id && msg.sender_id.startsWith("drone")) {
        setDrones(prev => {
          const existing = prev[msg.sender_id] || {};
          // Relays and reconnecting WebSockets can deliver an older UDP
          // datagram after a newer one. Never let that move a drone backwards
          // on the map or refresh its telemetry liveness.
          const incomingRaw = msg.telemetry?.timestamp ?? msg.timestamp;
          let incomingTimestamp = Number(incomingRaw);
          if (Number.isFinite(incomingTimestamp) && incomingTimestamp < 1e11) {
            incomingTimestamp = incomingTimestamp * 1000;
          }
          const currentTimestamp = Number(existing.telemetryTimestamp);
          if (Number.isFinite(incomingTimestamp) && Number.isFinite(currentTimestamp) && incomingTimestamp < currentTimestamp) {
            console.debug("Ignoring out-of-order telemetry", {
              droneId: msg.sender_id,
              incomingTimestamp,
              currentTimestamp,
            });
            return prev;
          }

          let path = existing.path || [];
          if (msg.telemetry?.latitude && msg.telemetry?.longitude) {
            path = [...path, [msg.telemetry.latitude, msg.telemetry.longitude]].slice(-100);
          }

          let sanitizedTelemetry = { ...(existing.telemetry || {}) };
          for (const [k, v] of Object.entries(msg.telemetry || {})) {
            if (v !== null && v !== undefined) {
              sanitizedTelemetry[k] = v;
            }
          }
          if (sanitizedTelemetry.battery_level !== undefined && sanitizedTelemetry.battery_level !== null) {
            if (isNaN(sanitizedTelemetry.battery_level) || !isFinite(sanitizedTelemetry.battery_level)) {
              sanitizedTelemetry.battery_level = null;
            } else {
              sanitizedTelemetry.battery_level = Math.max(0, Math.min(100, Math.round(sanitizedTelemetry.battery_level)));
            }
          }

          const now = Date.now();
          return {
            ...prev,
            [msg.sender_id]: {
              ...existing,
              id: msg.sender_id,
              status: "CONNECTED",
              telemetry: sanitizedTelemetry,
              telemetryTimestamp: Number.isFinite(incomingTimestamp) ? incomingTimestamp : existing.telemetryTimestamp,
              lastSeen: now,
              lastTelemetry: now,
              path,
              commandState: existing.commandState || { action: null, state: 'IDLE', cmd_id: null }
            }
          };
        });
      }
    });

    manager.subscribe(MessageType.STATUS, (msg) => {
      let severity = 'INFO';
      if (msg.severity) {
        const sev = msg.severity.toLowerCase();
        if (sev === 'error') severity = 'ERROR';
        else if (sev === 'critical') severity = 'CRITICAL';
        else if (sev === 'warning') severity = 'WARNING';
      }
      let source = 'PX4';
      let event = 'STATUS_TEXT';

      if (severity === 'ERROR' || severity === 'CRITICAL') {
        source = 'DRONEOS';
        event = 'BACKEND_ERROR';
      }

      addLog(`ACK from ${msg.sender_id}: ${msg.status_text}`, severity, source, msg.sender_id, event);
    });

    manager.subscribe(MessageType.COMMAND_LIFECYCLE, (msg) => {
      setDrones(prev => {
        const drone = prev[msg.sender_id];
        if (!drone) return prev;
        const currentCmdId = drone.commandState?.cmd_id;
        const isCurrentCommand = Boolean(msg.cmd_id && currentCmdId && msg.cmd_id === currentCmdId);
        console.info("RECV LIFECYCLE", {
          sender_id: msg.sender_id,
          target_id: msg.target_id,
          action: msg.action,
          stage: msg.stage,
          cmd_id: msg.cmd_id,
          currentCmdId,
          acceptedForUi: isCurrentCommand,
        });
        // Late lifecycle events (for example HOVER after a movement release)
        // must not replace a newer LAND/RTL command in the UI.
        if (!isCurrentCommand) return prev;
        return {
          ...prev,
          [msg.sender_id]: {
            ...drone,
            commandState: {
              ...drone.commandState,
              action: msg.action,
              state: msg.stage,
              reason: msg.reason,
              cmd_id: msg.cmd_id || (drone.commandState ? drone.commandState.cmd_id : undefined)
            }
          }
        };
      });

      let severity = 'INFO';
      if (msg.stage === 'REJECTED' || msg.stage === 'FAILED' || msg.stage === 'TIMEOUT') severity = 'ERROR';
      addLog(`COMMAND ${msg.action.toUpperCase()}: ${msg.stage}${msg.reason ? ` (${msg.reason})` : ''}`, severity, 'DRONEOS', msg.sender_id, `COMMAND_${msg.stage}`);
    });

    manager.subscribe(MessageType.ERROR, (msg) => {
      addLog(`COMMAND FAILED: ${msg.error_msg}`, 'ERROR', 'MAVSDK', msg.sender_id, 'ERROR');
      setDrones(prev => {
        const drone = prev[msg.sender_id];
        if (!drone) return prev;
        return {
          ...prev,
          [msg.sender_id]: {
            ...drone,
            commandState: { ...drone.commandState, state: 'REJECTED' },
            diagnostics: { ...(drone.diagnostics || {}), last_error: msg.error_msg }
          }
        };
      });
    });

    manager.subscribe(MessageType.PARAM_RESPONSE, (msg) => {
      setDrones(prev => {
        const drone = prev[msg.sender_id];
        if (!drone) return prev;

        let updatedParams = { ...(drone.parameters || {}) };
        let updatedHistory = [...(drone.paramHistory || [])];

        if (msg.action === "read_all" && msg.parameters) {
          updatedParams = msg.parameters;
        } else if (msg.success && msg.param_name !== null) {
          const oldVal = updatedParams[msg.param_name];
          updatedParams[msg.param_name] = msg.param_value;

          if (msg.action === "write") {
            updatedHistory.unshift({
              time: Date.now(),
              name: msg.param_name,
              old_value: oldVal,
              new_value: msg.param_value,
              status: 'SUCCESS'
            });
          }
        }

        if (msg.message && !msg.success) {
          addLog(`Param Error from ${msg.sender_id}: ${msg.message}`);
          if (msg.action === "write" && msg.param_name) {
            updatedHistory.unshift({
              time: Date.now(),
              name: msg.param_name,
              old_value: updatedParams[msg.param_name],
              new_value: msg.param_value,
              status: 'FAILED',
              error: msg.message
            });
          }
        }

        // Keep bounded history
        if (updatedHistory.length > 50) updatedHistory = updatedHistory.slice(0, 50);

        return {
          ...prev,
          [msg.sender_id]: {
            ...drone,
            parameters: updatedParams,
            paramHistory: updatedHistory,
            paramSyncState: { pending: false, lastSync: Date.now(), lastAction: msg.action, lastParam: msg.param_name }
          }
        };
      });
    });

    manager.subscribe(MessageType.DIAGNOSTICS, (msg) => {
      setDrones(prev => {
        const drone = prev[msg.sender_id];
        if (!drone) return prev;
        return {
          ...prev,
          [msg.sender_id]: {
            ...drone,
            diagnostics: msg.diagnostics
          }
        };
      });
    });

    manager.subscribe(MessageType.SWARM_STATE, (msg) => {
      setSwarmState(prev => ({
        ...prev,
        [msg.sender_id]: msg
      }));
    });

    manager.subscribe(MessageType.PEER_STATE, (msg) => {
      setDrones(prev => {
        const drone = prev[msg.sender_id];
        if (!drone) return prev;
        return {
          ...prev,
          [msg.sender_id]: {
            ...drone,
            current_task: msg.current_task
          }
        };
      });
    });

    manager.subscribe(MessageType.DETECTION, (msg, sourceUrl = null) => {
      if (!msg || !Array.isArray(msg.detections)) return;
      const droneId = msg.sender_id || "unknown";
      const isGfsMsg = droneId.toLowerCase() === "gfs" || Boolean(msg.gfs_instance_id) || msg.detections.some(d => String(d?.id || d?.global_id || "").startsWith("G-"));
      if (isGfsMsg && sourceUrl) {
        if (!primaryGfsRelayUrlRef.current || !manager.connectionStates?.[primaryGfsRelayUrlRef.current] || manager.connectionStates[primaryGfsRelayUrlRef.current]?.state === "DISCONNECTED") {
          primaryGfsRelayUrlRef.current = sourceUrl;
        }
        if (primaryGfsRelayUrlRef.current !== sourceUrl) {
          return;
        }
      }
      const isSynthetic = Boolean(msg.synthetic);
      const now = Date.now();

      // Buffer incoming detection events while snapshot request is in flight
      if (isSnapshotPendingRef.current) {
        eventBufferRef.current.push({ msg, droneId, isSynthetic, now });
        return;
      }

      setGarbage(prev => {
        for (const item of msg.detections) {
          if (!prev[item.id] || item.status === 'new') {
            const confPct = Math.round((Number(item.confidence) || 0) * 100);
            addLog(
              `Garbage detected by ${droneId}: ${item.label || 'rubbish'} (${confPct}% conf)${isSynthetic ? ' [SYNTHETIC]' : ''}`,
              'INFO',
              'PERCEPTION',
              droneId,
              'GARBAGE_NEW'
            );
          }
        }
        const nextGarbage = mergeDetections(
          prev,
          msg.detections,
          droneId,
          now,
          dismissedGarbageIdsRef.current,
          isSynthetic,
          tombstonesRef.current,
          dismissedPositionsRef.current
        );
        savePersistedGarbage(typeof window !== 'undefined' ? window.localStorage : null, nextGarbage);
        savePersistedTombstones(typeof window !== 'undefined' ? window.localStorage : null, tombstonesRef.current);
        safeStorageSet("PhoneOS_GarbageCleared", "false");
        return nextGarbage;
      });
    });

    manager.subscribe("gfs_snapshot_response", (msg, sourceUrl = null) => {
      if (!msg) return;
      if (sourceUrl) {
        if (!primaryGfsRelayUrlRef.current || !manager.connectionStates?.[primaryGfsRelayUrlRef.current] || manager.connectionStates[primaryGfsRelayUrlRef.current]?.state === "DISCONNECTED") {
          primaryGfsRelayUrlRef.current = sourceUrl;
        }
        if (primaryGfsRelayUrlRef.current !== sourceUrl) {
          return;
        }
      }
      if (currentSnapshotRequestIdRef.current && msg.request_id && msg.request_id !== currentSnapshotRequestIdRef.current) {
        console.debug("Ignoring mismatched snapshot response", msg.request_id, "expected", currentSnapshotRequestIdRef.current);
        flushBufferedDetections(false);
        return;
      }
      if (snapshotTimeoutRef.current) {
        clearTimeout(snapshotTimeoutRef.current);
        snapshotTimeoutRef.current = null;
      }
      currentSnapshotRequestIdRef.current = null;
      isSnapshotPendingRef.current = false;

      let scopeReset = false;
      if (msg.gfs_instance_id && snapshotGfsInstanceIdRef.current && msg.gfs_instance_id !== snapshotGfsInstanceIdRef.current) {
        snapshotRevisionRef.current = 0;
        snapshotWatermarkRef.current = 0;
        eventBufferRef.current = [];
        scopeReset = true;
      }
      if (msg.gfs_instance_id) {
        snapshotGfsInstanceIdRef.current = msg.gfs_instance_id;
      }

      const incomingRev = Number(msg.snapshot_revision || 0);
      if (incomingRev > 0 && incomingRev < snapshotRevisionRef.current) {
        console.warn("Ignoring stale snapshot response with revision", incomingRev, "expected >=", snapshotRevisionRef.current);
        flushBufferedDetections(false);
        return;
      }
      if (incomingRev > snapshotRevisionRef.current) {
        eventBufferRef.current = [];
      }
      snapshotRevisionRef.current = Math.max(snapshotRevisionRef.current, incomingRev);
      const watermarkId = Number(msg.watermark_event_id || 0);
      const isCleared = Boolean(msg.cleared);
      if (isCleared) {
        snapshotWatermarkRef.current = 0;
        eventBufferRef.current = [];
      } else {
        snapshotWatermarkRef.current = scopeReset ? watermarkId : Math.max(snapshotWatermarkRef.current, watermarkId);
      }

      setGarbage(prev => {
        let current = reconcileSnapshot(
          prev,
          msg.objects || [],
          tombstonesRef.current,
          msg.tombstones || {},
          watermarkId,
          dismissedGarbageIdsRef.current,
          dismissedPositionsRef.current,
          msg.gfs_instance_id || null,
          isCleared
        );

        // Process buffered events arriving while snapshot was in flight
        const buffered = [...eventBufferRef.current];
        eventBufferRef.current = [];
        isSnapshotPendingRef.current = false;

        if (!isCleared) {
          for (const item of buffered) {
            // Check if event is covered by snapshot watermark
            if (isEventCoveredByWatermark(item.msg, snapshotWatermarkRef.current)) {
              continue;
            }
            current = mergeDetections(
              current,
              item.msg.detections,
              item.droneId,
              item.now,
              dismissedGarbageIdsRef.current,
              item.isSynthetic,
              tombstonesRef.current,
              dismissedPositionsRef.current
            );
          }
        }

        savePersistedGarbage(typeof window !== 'undefined' ? window.localStorage : null, current);
        savePersistedTombstones(typeof window !== 'undefined' ? window.localStorage : null, tombstonesRef.current);
        safeStorageSet("PhoneOS_GarbageCleared", isCleared ? "true" : "false");
        return current;
      });

      addLog(
        `Reconciled GFS snapshot (${(msg.objects || []).length} active, ${Object.keys(msg.tombstones || {}).length} tombstones, rev=${incomingRev})`,
        'INFO',
        'GFS',
        null,
        'GFS_SNAPSHOT_RECONCILED'
      );
    });

    setWsManager(manager);

    const hbInterval = setInterval(() => {
      manager.send(new HeartbeatMessage(GS_ID, null, "active"));
    }, 1000);

    return () => {
      clearInterval(hbInterval);
      manager.disconnectAll();
    };
  }, [wsUrl, relayAuthToken, resetCounter]);

  const sendCommand = (action, params = null, targetIds = null, isEmergency = false) => {
    if (!wsManager || isConnected !== "CONNECTED") return;

    const targets = targetIds || Array.from(selectedDrones);
    if (targets.length === 0) return;

    targets.forEach(id => {
      // Prevent duplicate pending commands (unless MOVE which is streamable)
      const currentState = drones[id]?.commandState;
      if (currentState && currentState.state === 'SENDING' && currentState.action === action && action !== CommandAction.MOVE && action !== 'formation_update') {
        console.warn(`Command ${action} is already pending for ${id}. Deduplicating.`);
        return;
      }

      // Strict Command Gating
      const tel = drones[id]?.telemetry || {};

      if (action === CommandAction.TAKEOFF && tel.armed_state !== 'ARMED') {
        addLog(`TAKEOFF rejected by UI: not armed`, 'WARNING', 'PHONEOS', id, 'TAKEOFF_BLOCKED');
        return;
      }
      if (action === CommandAction.RTL && tel.home_valid === false) {
        addLog(`RTL rejected by UI: home invalid`, 'WARNING', 'PHONEOS', id, 'RTL_BLOCKED');
        return;
      }

      const cmd_id = `cmd_${Date.now()}_${id}`;
      console.info("COMMAND QUEUED", { target_id: id, action, cmd_id, timestamp: Date.now() });
      setDrones(prev => ({
        ...prev,
        [id]: {
          ...prev[id],
          commandState: { action, state: 'SENDING', cmd_id, timestamp: Date.now() }
        }
      }));

      if (isEmergency) {
        wsManager.send(new EmergencyMessage(GS_ID, id));
      } else {
        wsManager.send(new ControlMessage(GS_ID, action, params, id, cmd_id));
      }
      addLog(`Sent ${action} to ${id}`);
    });
  };

  const sendTerminalCommand = (text, targetIds = null, broadcast = false) => {
    if (!wsManager || isConnected !== "CONNECTED") return false;

    const targets = targetIds || Array.from(selectedDrones);
    if (targets.length === 0) return false;

    targets.forEach(id => {
      wsManager.send(new TerminalCommandMessage(GS_ID, text, id, broadcast));
    });
    return true;
  };

  const sendParamRequest = (action, param_name = null, param_value = null, param_type = null, targetId = null) => {
    if (!wsManager || isConnected !== "CONNECTED") return;

    const targets = targetId ? [targetId] : Array.from(selectedDrones);
    if (targets.length === 0) return;

    targets.forEach(id => {
      wsManager.send(new ParamRequestMessage(GS_ID, id, action, param_name, param_value, param_type));

      setDrones(prev => ({
        ...prev,
        [id]: {
          ...(prev[id] || {}),
          paramSyncState: { pending: true, lastSync: prev[id]?.paramSyncState?.lastSync || 0 }
        }
      }));
    });
  };

  // Command Reply Monitor
  useEffect(() => {
    const timeoutMonitor = setInterval(() => {
      const now = Date.now();
      setDrones(prev => {
        let changed = false;
        const nextDrones = { ...prev };
        for (const [id, drone] of Object.entries(nextDrones)) {
          if (drone.commandState && drone.commandState.state === 'SENDING') {
            if (now - drone.commandState.timestamp > 20000) {
              nextDrones[id] = {
                ...drone,
                commandState: { ...drone.commandState, state: 'NO_REPLY' }
              };
              changed = true;
              addLog(`No backend reply for ${id}`, 'WARNING', 'PHONEOS', id, 'COMMAND_NO_REPLY');
            }
          }
        }
        return changed ? nextDrones : prev;
      });
    }, 1000);
    return () => clearInterval(timeoutMonitor);
  }, []);

  const toggleSelect = (id) => {
    const newSet = new Set(selectedDrones);
    if (newSet.has(id)) newSet.delete(id);
    else newSet.add(id);
    setSelectedDrones(newSet);
  };

  const selectAll = () => setSelectedDrones(new Set(Object.keys(drones)));
  const selectNone = () => setSelectedDrones(new Set());
  const selectOnly = (id) => setSelectedDrones(new Set([id]));

  const value = {
    wsManager, isConnected, drones, selectedDrones, swarmState,
    wsUrl, setWsUrl, updateWsUrl, resetConnections, connectSimulation, showFirstRunPrompt, dismissFirstRunPrompt, getSwarmMLStatus,
    relayAuthToken, setRelayAuthToken, testMode, setTestMode, simMode, setSimMode, indoorMode, setIndoorMode, eventLog, nowMs, connectionError,
    sendCommand, sendTerminalCommand, sendParamRequest, toggleSelect, selectAll, selectNone, selectOnly, addLog,
    testOverrides, setTestOverride, clearTestOverrides, injectFailure, testSessionLog, clearTestSessionLog,
    garbage, dismissGarbage, clearGarbage, terminalLog, setTerminalLog, appendTerminalLog
  };

  return <DroneContext.Provider value={value}>{children}</DroneContext.Provider>;
};
