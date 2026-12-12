// Pure utility functions for merging, validating, and managing detected garbage markers

import { calculateDistance } from './geoUtils.js';

export const MAX_GARBAGE_ENTRIES = 500;
export const MULTI_DRONE_MERGE_RADIUS_M = 2.0;

export const LifecycleState = Object.freeze({
  PROVISIONAL: 'PROVISIONAL',
  CONFIRMED: 'CONFIRMED',
  REJECTED: 'REJECTED',
  RETIRED: 'RETIRED',
});

/**
 * Standard benchmark garbage targets (AirSim origin coordinates).
 * Gated behind explicit demo mode flag (never seeded into a real production session).
 */
export const DEFAULT_BENCHMARK_TARGETS = {
  'G-0ab2d222': {
    id: 'G-0ab2d222',
    global_id: 'G-0ab2d222',
    label: 'rubbish (demo)',
    status: 'ACTIVE',
    isDemo: true,
    synthetic: true,
    lat: 47.6414997000614,
    lon: -122.14008769986052,
    alt: 10.14,
    confidence: 0.68,
    hits: 75,
    reportingDrone: 'GFS',
    seenBy: ['drone1', 'drone3'],
    version: 36,
    firstSeen: 1794806842337,
    lastSeen: 1794806907545
  },
  'G-467e474f': {
    id: 'G-467e474f',
    global_id: 'G-467e474f',
    label: 'rubbish (demo)',
    status: 'ACTIVE',
    isDemo: true,
    synthetic: true,
    lat: 47.64163450006141,
    lon: -122.14008769986052,
    alt: 10.14,
    confidence: 0.68,
    hits: 74,
    reportingDrone: 'GFS',
    seenBy: ['drone2', 'drone4'],
    version: 36,
    firstSeen: 1794806842337,
    lastSeen: 1794806907545
  }
};

/**
 * Check whether demo targets are explicitly enabled via settings, environment or options.
 * @param {object} [options={}]
 * @returns {boolean}
 */
export function isDemoModeEnabled(options = {}) {
  if (options && options.enableDemo !== undefined) {
    return Boolean(options.enableDemo);
  }
  // Check localStorage setting toggle if in browser
  try {
    if (typeof window !== 'undefined' && window.localStorage) {
      const stored = window.localStorage.getItem('PhoneOS_DemoTargets');
      if (stored !== null) return stored === 'true';
    }
  } catch (e) {
    // Ignore storage errors
  }
  // Check Vite environment variable
  if (typeof import.meta !== 'undefined' && import.meta.env) {
    return import.meta.env.VITE_DEMO_TARGETS === 'true' || import.meta.env.VITE_DEMO_TARGETS === true;
  }
  if (typeof process !== 'undefined' && process.env) {
    return process.env.VITE_DEMO_TARGETS === 'true';
  }
  return false;
}

/**
 * Get default benchmark targets only if demo mode is explicitly enabled.
 * In a real production session, returns an empty object {}.
 * @param {object} [options={}]
 * @returns {Record<string, object>}
 */
export function getInitialBenchmarkTargets(options = {}) {
  if (isDemoModeEnabled(options)) {
    return JSON.parse(JSON.stringify(DEFAULT_BENCHMARK_TARGETS));
  }
  return {};
}

/**
 * Validate coordinates and confidence for an incoming detection item.
 */
export function isValidDetectionItem(item) {
  if (!item || typeof item !== 'object') return false;
  const itemId = item.id || item.global_id;
  if (!itemId || typeof itemId !== 'string') return false;

  // Retirement events only require a valid string ID
  if (item.status === 'RETIRED' || item.event_type === 'GLOBAL_OBJECT_RETIRED') {
    return true;
  }

  const lat = Number(item.lat);
  const lon = Number(item.lon);
  const conf = Number(item.confidence);

  if (!Number.isFinite(lat) || !Number.isFinite(lon) || !Number.isFinite(conf)) return false;
  if (lat < -90 || lat > 90 || lon < -180 || lon > 180) return false;
  // Reject (0, 0) default/uninitialized coordinates
  if (Math.abs(lat) < 1e-6 && Math.abs(lon) < 1e-6) return false;
  if (conf < 0 || conf > 1.0) return false;

  return true;
}

/**
 * Merge newly received detection items into the current garbage state dictionary.
 * Pure function - returns a new dictionary without mutating arguments.
 * Enforces version-aware lifecycle management, tombstone durability, and idempotent retirement.
 *
 * @param {Record<string, object>} prevById - Existing garbage state mapped by item id
 * @param {Array<object>} items - Incoming detection items from DetectionMessage or GFS Outbox
 * @param {string} droneId - Reporting drone sender_id
 * @param {number} nowMs - Current epoch millisecond timestamp
 * @param {Set<string>|Array<string>} dismissedIds - IDs explicitly dismissed by operator
 * @param {boolean} isSynthetic - Whether message is flagged synthetic
 * @param {Record<string, {retiredAt: number, version: number}>} tombstones - Tombstone registry
 * @returns {Record<string, object>} Updated garbage state dictionary
 */
function cameraRefsOf(item, localDroneId) {
  if (item.camera_refs && typeof item.camera_refs === 'object' && !Array.isArray(item.camera_refs)) {
    return item.camera_refs;
  }
  const id = item.id || '';
  if (localDroneId && id.startsWith(`${localDroneId}-s`) && /-s\d+-g\d+$/.test(id)) {
    return { [localDroneId]: id };
  }
  return {};
}

export function mergeDetections(
  prevById = {},
  items = [],
  droneId = 'unknown',
  nowMs = Date.now(),
  dismissedIds = new Set(),
  isSynthetic = false,
  tombstones = {},
  dismissedPositions = []
) {
  const dismissedSet = dismissedIds instanceof Set ? dismissedIds : new Set(dismissedIds || []);
  const dismissedPosList = Array.isArray(dismissedPositions) ? dismissedPositions : [];
  const nextById = { ...prevById };

  for (const dismissedId of dismissedSet) {
    delete nextById[dismissedId];
  }

  // Build sourceId -> markerKey lookup so moved sources still update their merged marker
  const sourceToKey = {};
  for (const [key, obj] of Object.entries(nextById)) {
    sourceToKey[key] = key;
    if (obj && obj.sourceHits && typeof obj.sourceHits === 'object') {
      for (const sid of Object.keys(obj.sourceHits)) {
        sourceToKey[sid] = key;
      }
    }
    if (obj && obj.sourcePositions && typeof obj.sourcePositions === 'object') {
      for (const sid of Object.keys(obj.sourcePositions)) {
        sourceToKey[sid] = key;
      }
    }
  }

  for (const rawItem of items) {
    if (!isValidDetectionItem(rawItem)) continue;
    const itemId = rawItem.id || rawItem.global_id;
    if (dismissedSet.has(itemId)) continue;
    const isGlobalCandidate = String(itemId).startsWith('G-') || Boolean(rawItem.global_id);
    if (
      isGlobalCandidate &&
      dismissedPosList.some((p) => p && calculateDistance(Number(rawItem.lat), Number(rawItem.lon), Number(p.lat), Number(p.lon)) <= 2.0)
    ) {
      continue;
    }
    const isRetired = rawItem.status === 'RETIRED' || rawItem.event_type === 'GLOBAL_OBJECT_RETIRED';
    const incomingVersion = rawItem.version !== undefined ? Number(rawItem.version) : 0;

    // 1. LIFECYCLE RULE: Retirement Event Handling
    if (isRetired) {
      const existingTombstone = tombstones[itemId];
      const maxVersion = Math.max(incomingVersion, existingTombstone ? existingTombstone.version : 0);
      tombstones[itemId] = {
        retiredAt: nowMs,
        version: maxVersion,
      };
      // Idempotently remove from active map
      delete nextById[itemId];
      continue;
    }

    // 2. LIFECYCLE RULE: Tombstone Check & Resurrection Prevention
    const tombstone = tombstones[itemId];
    if (tombstone) {
      // Reactivation is supported ONLY if explicitly allowed by GFS with status 'REACTIVATED' and strictly higher version
      const isExplicitReactivation = (rawItem.status === 'REACTIVATED') && (incomingVersion > tombstone.version);
      if (isExplicitReactivation) {
        delete tombstones[itemId];
      } else {
        // Delayed older updates or unauthenticated resurrections are dropped
        continue;
      }
    }

    const syntheticFlag = Boolean(rawItem.synthetic || isSynthetic);
    const cameraRefs = cameraRefsOf(rawItem, isGlobalCandidate || syntheticFlag ? null : droneId);
    let incomingLifecycle = rawItem.lifecycle_state;
    if (!incomingLifecycle) {
      if (isRetired) {
        incomingLifecycle = LifecycleState.RETIRED;
      } else if (rawItem.global_id || itemId.startsWith('G-')) {
        // Fallback: If lifecycle_state is not explicitly provided on a global object, check multi-drone corroboration
        const hasMultiDrone = (Array.isArray(rawItem.source_drones) && rawItem.source_drones.length >= 2) || (rawItem.source_count && rawItem.source_count >= 2);
        incomingLifecycle = hasMultiDrone ? LifecycleState.CONFIRMED : LifecycleState.PROVISIONAL;
      } else {
        incomingLifecycle = LifecycleState.PROVISIONAL;
      }
    }

    // 3. LIFECYCLE RULE: Version-Aware Update for Existing ID (or mapped sourceId)
    const mappedExistingKey = nextById[itemId]
      ? itemId
      : (!isGlobalCandidate && sourceToKey[itemId] && nextById[sourceToKey[itemId]] ? sourceToKey[itemId] : null);
    if (mappedExistingKey) {
      const existing = nextById[mappedExistingKey];
      const existingVersion = existing.version !== undefined ? Number(existing.version) : null;

      // Reject delayed older version updates for the same object
      if (rawItem.version !== undefined && existingVersion !== null && incomingVersion < existingVersion) {
        continue;
      }

      const seenBy = Array.isArray(existing.seenBy) ? [...existing.seenBy] : [existing.reportingDrone || droneId];
      if (!seenBy.includes(droneId)) seenBy.push(droneId);

      const isGlobal = mappedExistingKey.startsWith('G-') || Boolean(existing.global_id) || isGlobalCandidate;

      if (isGlobal && !isGlobalCandidate) {
        // GFS objects stay authoritative: local updates must not change G- position, state, or inflate hits
        nextById[mappedExistingKey] = {
          ...existing,
          lastSeen: nowMs,
          seenBy,
          cameraRefs: { ...existing.cameraRefs, ...cameraRefs },
        };
        continue;
      }

      let resolvedLifecycle = existing.lifecycle_state || LifecycleState.PROVISIONAL;
      let resolvedMethod = rawItem.confirmation_method || existing.confirmation_method || null;
      if (incomingLifecycle === LifecycleState.CONFIRMED) {
        resolvedLifecycle = LifecycleState.CONFIRMED;
      } else if (!isGlobal && seenBy.length >= 2) {
        resolvedLifecycle = LifecycleState.CONFIRMED;
        resolvedMethod = 'APP_MULTI_DRONE';
      }

      const nextSourceHits = isGlobal
        ? existing.sourceHits
        : { ...(existing.sourceHits || { [mappedExistingKey]: Number(existing.hits || 1) }), [itemId]: Number(rawItem.hits || 1) };
      const nextSourcePositions = isGlobal
        ? existing.sourcePositions
        : { ...(existing.sourcePositions || { [mappedExistingKey]: { lat: Number(existing.lat), lon: Number(existing.lon) } }), [itemId]: { lat: Number(rawItem.lat), lon: Number(rawItem.lon) } };

      let updatedLat = isGlobal ? Number(rawItem.lat) : existing.lat;
      let updatedLon = isGlobal ? Number(rawItem.lon) : existing.lon;
      let updatedHits = isGlobal ? Math.max(existing.hits, Number(rawItem.hits || 1)) : existing.hits;
      if (!isGlobal && nextSourceHits && nextSourcePositions) {
        updatedHits = Object.values(nextSourceHits).reduce((acc, v) => acc + Number(v || 0), 0);
        const posVals = Object.values(nextSourcePositions);
        if (posVals.length > 0) {
          updatedLat = posVals.reduce((acc, p) => acc + Number(p.lat), 0) / posVals.length;
          updatedLon = posVals.reduce((acc, p) => acc + Number(p.lon), 0) / posVals.length;
        }
      }

      nextById[mappedExistingKey] = {
        ...existing,
        cameraRefs: { ...existing.cameraRefs, ...cameraRefs },
        lat: updatedLat,
        lon: updatedLon,
        confidence: Math.max(existing.confidence, Number(rawItem.confidence)),
        hits: updatedHits,
        sourceHits: nextSourceHits,
        sourcePositions: nextSourcePositions,
        lastSeen: nowMs,
        seenBy,
        altitude_agl: rawItem.altitude_agl !== undefined ? rawItem.altitude_agl : existing.altitude_agl,
        synthetic: Boolean(existing.synthetic || syntheticFlag),
        version: rawItem.version !== undefined ? Math.max(incomingVersion, existingVersion || 0) : existing.version,
        gfs_instance_id: rawItem.gfs_instance_id || existing.gfs_instance_id || null,
        status: rawItem.status || existing.status || 'ACTIVE',
        lifecycle_state: resolvedLifecycle,
        confirmation_method: resolvedMethod,
        provisional_reason: (resolvedLifecycle === LifecycleState.CONFIRMED) ? null : (rawItem.provisional_reason || existing.provisional_reason || null),
      };
      sourceToKey[itemId] = mappedExistingKey;

      if (isGlobal) {
        // Subsume any co-located local tracks that coincide with this global object without inflating G- hits
        for (const [key, locObj] of Object.entries(nextById)) {
          if (key === mappedExistingKey) continue;
          if (key.startsWith('G-') || locObj.global_id) continue;
          const d = calculateDistance(Number(rawItem.lat), Number(rawItem.lon), locObj.lat, locObj.lon);
          if (d <= MULTI_DRONE_MERGE_RADIUS_M) {
            nextById[mappedExistingKey].cameraRefs = { ...locObj.cameraRefs, ...nextById[mappedExistingKey].cameraRefs };
            if (Array.isArray(locObj.seenBy)) {
              for (const s of locObj.seenBy) {
                if (!nextById[mappedExistingKey].seenBy.includes(s)) nextById[mappedExistingKey].seenBy.push(s);
              }
            }
            delete nextById[key];
          }
        }
      }
      continue;
    }

    // 4. Rule B: Proximity merge (merge into closest existing object within radius)
    const isGlobalObject = itemId.startsWith('G-') || Boolean(rawItem.global_id);
    let matchedKey = null;
    let minDistance = Infinity;

    if (!isGlobalObject) {
      for (const [key, existing] of Object.entries(nextById)) {
        if (dismissedSet.has(key)) continue;
        // Two distinct local tracks from the SAME drone must NEVER be merged together by proximity.
        // DroneOS TrackAggregator already performs local clustering. If two local tracks exist for the
        // same drone, they represent physically distinct local targets.
        if (!existing.id.startsWith('G-') && !existing.global_id) {
          const isSameDrone = (existing.reportingDrone === droneId) ||
            (Array.isArray(existing.seenBy) && existing.seenBy.includes(droneId) && existing.seenBy.length === 1);
          if (isSameDrone && existing.id !== itemId) {
            continue;
          }
        }
        const d = calculateDistance(rawItem.lat, rawItem.lon, existing.lat, existing.lon);
        if (d <= MULTI_DRONE_MERGE_RADIUS_M && d < minDistance) {
          minDistance = d;
          matchedKey = key;
        }
      }
    }

    if (matchedKey !== null) {
      const existing = nextById[matchedKey];
      const seenBy = Array.isArray(existing.seenBy) ? [...existing.seenBy] : [existing.reportingDrone || droneId];
      if (!seenBy.includes(droneId)) seenBy.push(droneId);

      const matchedIsGlobal = matchedKey.startsWith('G-') || Boolean(existing.global_id);
      if (matchedIsGlobal) {
        // GFS objects stay authoritative: local updates must not change G- position, state, or inflate hits
        nextById[matchedKey] = {
          ...existing,
          lastSeen: nowMs,
          seenBy,
          cameraRefs: { ...existing.cameraRefs, ...cameraRefs },
        };
        continue;
      }

      const nextSourceHits = {
        ...(existing.sourceHits || { [matchedKey]: Number(existing.hits || 1) }),
        [itemId]: Number(rawItem.hits || 1),
      };
      const nextSourcePositions = {
        ...(existing.sourcePositions || { [matchedKey]: { lat: Number(existing.lat), lon: Number(existing.lon) } }),
        [itemId]: { lat: Number(rawItem.lat), lon: Number(rawItem.lon) },
      };
      const totalHits = Object.values(nextSourceHits).reduce((acc, v) => acc + Number(v || 0), 0);
      const posVals = Object.values(nextSourcePositions);
      const avgLat = posVals.reduce((acc, p) => acc + Number(p.lat), 0) / posVals.length;
      const avgLon = posVals.reduce((acc, p) => acc + Number(p.lon), 0) / posVals.length;

      const isConfirmed = seenBy.length >= 2 || existing.lifecycle_state === LifecycleState.CONFIRMED;
      nextById[matchedKey] = {
        ...existing,
        cameraRefs: { ...existing.cameraRefs, ...cameraRefs },
        lat: avgLat,
        lon: avgLon,
        confidence: Math.max(existing.confidence, Number(rawItem.confidence)),
        hits: totalHits,
        sourceHits: nextSourceHits,
        sourcePositions: nextSourcePositions,
        lastSeen: nowMs,
        seenBy,
        synthetic: Boolean(existing.synthetic || syntheticFlag),
        lifecycle_state: isConfirmed ? LifecycleState.CONFIRMED : LifecycleState.PROVISIONAL,
        confirmation_method: seenBy.length >= 2 ? (existing.confirmation_method || 'APP_MULTI_DRONE') : existing.confirmation_method,
        provisional_reason: isConfirmed ? null : (existing.provisional_reason || 'SINGLE_DRONE'),
      };
      sourceToKey[itemId] = matchedKey;
      continue;
    }

    // 5. Rule C: New object
    nextById[itemId] = {
      id: itemId,
      cameraRefs,
      label: rawItem.label || 'rubbish',
      confidence: Number(rawItem.confidence),
      lat: Number(rawItem.lat),
      lon: Number(rawItem.lon),
      hits: Number(rawItem.hits || 1),
      sourceHits: isGlobalObject ? undefined : { [itemId]: Number(rawItem.hits || 1) },
      sourcePositions: isGlobalObject ? undefined : { [itemId]: { lat: Number(rawItem.lat), lon: Number(rawItem.lon) } },
      altitude_agl: rawItem.altitude_agl !== undefined ? rawItem.altitude_agl : null,
      firstSeen: nowMs,
      lastSeen: nowMs,
      reportingDrone: droneId,
      seenBy: [droneId],
      synthetic: syntheticFlag,
      version: rawItem.version !== undefined ? incomingVersion : undefined,
      gfs_instance_id: rawItem.gfs_instance_id || null,
      status: rawItem.status || 'ACTIVE',
      lifecycle_state: incomingLifecycle,
      confirmation_method: rawItem.confirmation_method || null,
      provisional_reason: rawItem.provisional_reason || (incomingLifecycle === LifecycleState.PROVISIONAL ? 'SINGLE_DRONE' : null),
    };
    sourceToKey[itemId] = itemId;

    if (isGlobalObject) {
      // If switching GFS instances, replace old G- markers within 2m from a different gfs_instance_id
      const incomingGfsId = rawItem.gfs_instance_id || null;
      if (incomingGfsId) {
        for (const [key, oldObj] of Object.entries(nextById)) {
          if (key === itemId) continue;
          if ((key.startsWith('G-') || oldObj.global_id) && oldObj.gfs_instance_id && oldObj.gfs_instance_id !== incomingGfsId) {
            if (calculateDistance(Number(rawItem.lat), Number(rawItem.lon), oldObj.lat, oldObj.lon) <= 2.0) {
              nextById[itemId].cameraRefs = { ...oldObj.cameraRefs, ...nextById[itemId].cameraRefs };
              delete nextById[key];
            }
          }
        }
      }
      // Subsume any co-located local tracks that were created before this global object arrived
      for (const [key, locObj] of Object.entries(nextById)) {
        if (key === itemId) continue;
        if (key.startsWith('G-') || locObj.global_id) continue;
        const d = calculateDistance(Number(rawItem.lat), Number(rawItem.lon), locObj.lat, locObj.lon);
        if (d <= MULTI_DRONE_MERGE_RADIUS_M) {
          nextById[itemId].cameraRefs = { ...locObj.cameraRefs, ...nextById[itemId].cameraRefs };
          if (Array.isArray(locObj.seenBy)) {
            for (const s of locObj.seenBy) {
              if (!nextById[itemId].seenBy.includes(s)) nextById[itemId].seenBy.push(s);
            }
          }
          delete nextById[key];
        }
      }
    }
  }

  // Bound to MAX_GARBAGE_ENTRIES (500), dropping oldest by lastSeen
  const keys = Object.keys(nextById);
  if (keys.length > MAX_GARBAGE_ENTRIES) {
    const sorted = keys.map(k => nextById[k]).sort((a, b) => a.lastSeen - b.lastSeen);
    const excess = keys.length - MAX_GARBAGE_ENTRIES;
    for (let i = 0; i < excess; i++) {
      delete nextById[sorted[i].id];
    }
  }

  return nextById;
}

/**
 * Load persisted tombstones from storage (localStorage or storage adapter).
 * @param {Storage|object} storage
 * @returns {Record<string, {retiredAt: number, version: number}>}
 */
export function loadPersistedTombstones(storage) {
  if (!storage) return {};
  try {
    const raw = typeof storage.getItem === 'function' ? storage.getItem('PhoneOS_Tombstones') : storage['PhoneOS_Tombstones'];
    return raw ? JSON.parse(raw) : {};
  } catch (e) {
    return {};
  }
}

/**
 * Save tombstones into persistent storage.
 * @param {Storage|object} storage
 * @param {Record<string, {retiredAt: number, version: number}>} tombstones
 */
export function savePersistedTombstones(storage, tombstones) {
  if (!storage) return;
  try {
    const serialized = JSON.stringify(tombstones || {});
    if (typeof storage.setItem === 'function') {
      storage.setItem('PhoneOS_Tombstones', serialized);
    } else {
      storage['PhoneOS_Tombstones'] = serialized;
    }
  } catch (e) {
    // Ignore quota or private browsing errors gracefully
  }
}

/**
 * Load persisted active garbage markers from storage (localStorage or storage adapter).
 * Safely recovers from missing or corrupted storage.
 * When storage has no prior markers, benchmark targets are ONLY seeded if demo mode is enabled.
 * @param {Storage|object} storage
 * @param {object} [options={}]
 * @returns {Record<string, object>}
 */
export function loadPersistedGarbage(storage, options = {}) {
  if (!storage) return getInitialBenchmarkTargets(options);
  try {
    const raw = typeof storage.getItem === 'function' ? storage.getItem('PhoneOS_Garbage') : storage['PhoneOS_Garbage'];
    if (raw) {
      const parsed = JSON.parse(raw);
      if (parsed && typeof parsed === 'object' && Object.keys(parsed).length > 0) {
        return parsed;
      }
    }
    return getInitialBenchmarkTargets(options);
  } catch (e) {
    return getInitialBenchmarkTargets(options);
  }
}

/**
 * Save active garbage markers into persistent storage.
 * Gracefully handles quota and private browsing write failures.
 * @param {Storage|object} storage
 * @param {Record<string, object>} garbage
 */
export function savePersistedGarbage(storage, garbage) {
  if (!storage) return;
  try {
    const serialized = JSON.stringify(garbage || {});
    if (typeof storage.setItem === 'function') {
      storage.setItem('PhoneOS_Garbage', serialized);
    } else {
      storage['PhoneOS_Garbage'] = serialized;
    }
  } catch (e) {
    // Ignore quota or private browsing errors gracefully
  }
}

/**
 * Reconcile an authoritative GFS snapshot of global objects into current GCS state (Contract B).
 * Enforces authoritative tombstone synchronization, tombstone version precedence,
 * active version monotonicity, and watermark tracking.
 *
 * @param {Record<string, object>} currentGarbage
 * @param {Array<object>} snapshotObjects
 * @param {Record<string, {retiredAt: number, version: number}>} tombstones - Local tombstone registry (mutated in place)
 * @param {Record<string, {retiredAt: number, version: number}>} snapshotTombstones - Authoritative tombstones from snapshot
 * @param {number} watermarkEventId - Highest GFS outbox event ID covered by snapshot
 * @returns {Record<string, object>} Reconciled garbage dictionary
 */
export function reconcileSnapshot(
  currentGarbage = {},
  snapshotObjects = [],
  tombstones = {},
  snapshotTombstones = {},
  watermarkEventId = 0,
  dismissedIds = new Set(),
  dismissedPositions = [],
  snapshotGfsInstanceId = null,
  cleared = false
) {
  if (cleared) {
    if (tombstones && typeof tombstones === 'object') {
      for (const k of Object.keys(tombstones)) {
        delete tombstones[k];
      }
    }
    return {};
  }
  const dismissedSet = dismissedIds instanceof Set ? dismissedIds : new Set(dismissedIds || []);
  const dismissedPosList = Array.isArray(dismissedPositions) ? dismissedPositions : [];
  const next = { ...currentGarbage };

  for (const dismissedId of dismissedSet) {
    delete next[dismissedId];
  }

  // 1. Authoritative Tombstone Ingestion from Snapshot (resolves lost-storage race)
  if (snapshotTombstones && typeof snapshotTombstones === 'object') {
    for (const [id, sTomb] of Object.entries(snapshotTombstones)) {
      if (!sTomb) continue;
      const sVer = Number(sTomb.version !== undefined ? sTomb.version : 0);
      const existingTomb = tombstones[id];
      const maxVer = Math.max(sVer, existingTomb ? Number(existingTomb.version || 0) : 0);
      tombstones[id] = {
        retiredAt: sTomb.retiredAt || Date.now(),
        version: maxVer,
      };
      // If currentGarbage holds an item that is retired at or above its version, delete it
      if (next[id]) {
        const itemVer = Number(next[id].version !== undefined ? next[id].version : 0);
        if (itemVer <= maxVer) {
          delete next[id];
        }
      }
    }
  }

  // 2. Active Snapshot Objects Reconciliation
  for (const rawObj of snapshotObjects) {
    if (!rawObj || typeof rawObj !== 'object') continue;
    const id = rawObj.id || rawObj.global_id;
    if (!id || dismissedSet.has(id)) continue;
    if (
      dismissedPosList.some((p) => p && calculateDistance(Number(rawObj.lat), Number(rawObj.lon), Number(p.lat), Number(p.lon)) <= 2.0)
    ) {
      continue;
    }
    const incomingVer = Number(rawObj.version !== undefined ? rawObj.version : 0);

    // Check tombstone: if retired locally at >= snapshot version, drop snapshot object
    const tombstone = tombstones[id];
    if (tombstone) {
      if (incomingVer <= tombstone.version) {
        continue;
      } else {
        // Snapshot is strictly newer than tombstone: clear tombstone
        delete tombstones[id];
      }
    }

    // Check existing active: keep existing if already newer
    const existing = next[id];
    if (existing && existing.version !== undefined && Number(existing.version) > incomingVer) {
      continue;
    }

    const incomingLifecycle = rawObj.lifecycle_state || (
      (Array.isArray(rawObj.source_drones) && rawObj.source_drones.length >= 2)
        ? LifecycleState.CONFIRMED
        : LifecycleState.PROVISIONAL
    );
    const objGfsId = rawObj.gfs_instance_id || snapshotGfsInstanceId || null;
    next[id] = {
      id,
      cameraRefs: { ...existing?.cameraRefs, ...cameraRefsOf(rawObj) },
      label: rawObj.label || 'rubbish',
      confidence: Number(rawObj.confidence || 0.8),
      lat: Number(rawObj.lat),
      lon: Number(rawObj.lon),
      alt: rawObj.alt !== undefined ? Number(rawObj.alt) : null,
      hits: Number(rawObj.observation_count || rawObj.hits || 1),
      firstSeen: rawObj.first_seen_ms || Date.now(),
      lastSeen: rawObj.last_seen_ms || Date.now(),
      reportingDrone: 'GFS',
      seenBy: rawObj.source_drones || ['GFS'],
      version: incomingVer,
      gfs_instance_id: objGfsId,
      status: rawObj.status || 'ACTIVE',
      lifecycle_state: incomingLifecycle,
      confirmation_method: rawObj.confirmation_method || null,
      provisional_reason: rawObj.provisional_reason || (incomingLifecycle === LifecycleState.PROVISIONAL ? 'SINGLE_DRONE' : null),
      watermark_event_id: watermarkEventId
    };

    if (objGfsId) {
      for (const [key, oldObj] of Object.entries(next)) {
        if (key === id) continue;
        if ((key.startsWith('G-') || oldObj.global_id) && oldObj.gfs_instance_id && oldObj.gfs_instance_id !== objGfsId) {
          if (calculateDistance(Number(rawObj.lat), Number(rawObj.lon), oldObj.lat, oldObj.lon) <= 2.0) {
            next[id].cameraRefs = { ...oldObj.cameraRefs, ...next[id].cameraRefs };
            delete next[key];
          }
        }
      }
    }

    // Subsume any co-located local tracks that coincide with this authoritative global object
    for (const [key, locObj] of Object.entries(next)) {
      if (key === id) continue;
      if (key.startsWith('G-') || locObj.global_id) continue;
      const d = calculateDistance(Number(rawObj.lat), Number(rawObj.lon), locObj.lat, locObj.lon);
      if (d <= MULTI_DRONE_MERGE_RADIUS_M) {
        next[id].cameraRefs = { ...locObj.cameraRefs, ...next[id].cameraRefs };
        if (Array.isArray(locObj.seenBy)) {
          for (const s of locObj.seenBy) {
            if (!next[id].seenBy.includes(s)) next[id].seenBy.push(s);
          }
        }
        delete next[key];
      }
    }
  }
  return next;
}

/**
 * Filter garbage records to confirmed items only.
 * @param {Record<string, object>} garbage
 * @returns {Record<string, object>}
 */
export function getConfirmedGarbage(garbage = {}) {
  const result = {};
  for (const [id, item] of Object.entries(garbage || {})) {
    if (item && item.lifecycle_state === LifecycleState.CONFIRMED) {
      result[id] = item;
    }
  }
  return result;
}

/**
 * Filter garbage records to provisional items only.
 * @param {Record<string, object>} garbage
 * @returns {Record<string, object>}
 */
export function getProvisionalGarbage(garbage = {}) {
  const result = {};
  for (const [id, item] of Object.entries(garbage || {})) {
    if (item && item.lifecycle_state === LifecycleState.PROVISIONAL) {
      result[id] = item;
    }
  }
  return result;
}

/**
 * Return true if a live GFS detection event is already covered by a snapshot watermark.
 * Uses integer event_seq (not UUID event_id).
 */
export function isEventCoveredByWatermark(msg, watermarkEventSeq = 0) {
  if (!msg || typeof msg !== 'object') return false;
  const seq = Number(msg.event_seq);
  const wm = Number(watermarkEventSeq || 0);
  return Number.isFinite(seq) && seq > 0 && wm > 0 && seq <= wm;
}

export function shouldReplayBufferedDetection(event, snapshot, sourceUrl) {
  if (!event.isGfsMsg) return true;
  if (sourceUrl && event.sourceUrl && event.sourceUrl !== sourceUrl) return false;
  const instance = event.msg.gfs_instance_id;
  if (snapshot.gfs_instance_id && instance && instance !== snapshot.gfs_instance_id) return false;
  return !isEventCoveredByWatermark(event.msg, snapshot.watermark_event_id);
}

/**
 * Pick the next connected relay URL when the current primary relay disconnects.
 */
export function selectNextConnectedRelay(connections = {}, droppedUrl = null) {
  for (const [url, conn] of Object.entries(connections || {})) {
    if (url !== droppedUrl && conn && conn.connected) {
      return url;
    }
  }
  return null;
}
