import { evaluateTelemetryFreshness, evaluateDroneHealth, evaluatePreflightChecklist } from './DroneHealth.js';

function assert(cond, msg) {
  if (!cond) throw new Error(`Assertion failed: ${msg}`);
}

console.log('Running DroneHealth Freshness Tests...');
const now = Date.now();

// 1. Stale telemetry (>4s) even with fresh heartbeat (<1s) MUST be STALE, not LIVE or OFFLINE
const staleTelemetryFreshHeartbeat = {
  id: 'drone1',
  status: 'CONNECTED',
  lastTelemetry: now - 5000,
  lastHeartbeat: now - 500,
  lastSeen: now - 500,
  telemetry: { battery_level: 80, system_health: 'OK', gps_valid: true, flight_mode: 'LOITER' },
};
assert(
  evaluateTelemetryFreshness(staleTelemetryFreshHeartbeat) === 'STALE',
  `Expected STALE for 5s-old telemetry + 0.5s heartbeat, got ${evaluateTelemetryFreshness(staleTelemetryFreshHeartbeat)}`
);
assert(
  evaluateDroneHealth(staleTelemetryFreshHeartbeat) === 'WARNING',
  `Expected WARNING health for stale telemetry, got ${evaluateDroneHealth(staleTelemetryFreshHeartbeat)}`
);
assert(
  evaluatePreflightChecklist(staleTelemetryFreshHeartbeat).TELEMETRY === 'WARNING',
  `Expected WARNING preflight TELEMETRY for stale telemetry, got ${evaluatePreflightChecklist(staleTelemetryFreshHeartbeat).TELEMETRY}`
);

// 2. Fresh telemetry (<4s) -> LIVE
const freshTelemetry = {
  id: 'drone1',
  status: 'CONNECTED',
  lastTelemetry: now - 1000,
  lastHeartbeat: now - 1000,
  lastSeen: now - 1000,
  telemetry: { battery_level: 80, system_health: 'OK', gps_valid: true, flight_mode: 'LOITER' },
};
assert(evaluateTelemetryFreshness(freshTelemetry) === 'LIVE', 'Fresh telemetry must be LIVE');

// 3. Heartbeat-only drone (never sent telemetry) -> LIVE when heartbeat is fresh, STALE at 5s
const heartbeatOnlyFresh = { id: 'drone2', status: 'CONNECTED', lastHeartbeat: now - 500, lastSeen: now - 500 };
assert(evaluateTelemetryFreshness(heartbeatOnlyFresh) === 'LIVE', 'Fresh heartbeat-only must be LIVE');

const heartbeatOnlyStale = { id: 'drone2', status: 'CONNECTED', lastHeartbeat: now - 5000, lastSeen: now - 5000 };
assert(evaluateTelemetryFreshness(heartbeatOnlyStale) === 'STALE', '5s heartbeat-only must be STALE');

// 4. Both >8s -> OFFLINE
const offlineDrone = { id: 'drone3', status: 'CONNECTED', lastTelemetry: now - 9000, lastHeartbeat: now - 9000, lastSeen: now - 9000 };
assert(evaluateTelemetryFreshness(offlineDrone) === 'OFFLINE', '>8s traffic must be OFFLINE');

console.log('All DroneHealth Freshness Tests Passed!');
