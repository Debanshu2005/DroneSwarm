import assert from 'node:assert/strict';
import { decideMapFollow, MAP_MAX_ZOOM, TILE_SOURCES } from './mapFollow.js';
import { getDroneIcon, getGarbageIcon, clearIconCaches, roundHeading5 } from './mapIcons.js';

// --- Follow decision tests ---
{
  const d1 = decideMapFollow({
    targetLat: 47.6414,
    targetLon: -122.1401,
    lastFollowedLat: null,
    lastFollowedLon: null,
  });
  assert.equal(d1.shouldPan, true);
  assert.equal(d1.reason, 'follow');

  // Same lat/lon must NOT re-pan
  const dSame = decideMapFollow({
    targetLat: 47.6414,
    targetLon: -122.1401,
    lastFollowedLat: 47.6414,
    lastFollowedLon: -122.1401,
  });
  assert.equal(dSame.shouldPan, false);
  assert.equal(dSame.reason, 'unchanged');

  // Changed lat/lon pans
  const dMoved = decideMapFollow({
    targetLat: 47.6415,
    targetLon: -122.1401,
    lastFollowedLat: 47.6414,
    lastFollowedLon: -122.1401,
  });
  assert.equal(dMoved.shouldPan, true);

  // Never move while user is pinching/dragging/zooming (even if forceRecenter is true)
  const dInteracting = decideMapFollow({
    targetLat: 47.6415,
    targetLon: -122.1401,
    lastFollowedLat: 47.6414,
    lastFollowedLon: -122.1401,
    isUserInteracting: true,
    forceRecenter: true,
  });
  assert.equal(dInteracting.shouldPan, false);
  assert.equal(dInteracting.reason, 'user_interacting');

  // Paused after user drag/zoom
  const dPaused = decideMapFollow({
    targetLat: 47.6415,
    targetLon: -122.1401,
    lastFollowedLat: 47.6414,
    lastFollowedLon: -122.1401,
    isPaused: true,
  });
  assert.equal(dPaused.shouldPan, false);
  assert.equal(dPaused.reason, 'paused');

  // Paused while marker details are open
  const dDetails = decideMapFollow({
    targetLat: 47.6415,
    targetLon: -122.1401,
    lastFollowedLat: 47.6414,
    lastFollowedLon: -122.1401,
    isDetailsOpen: true,
  });
  assert.equal(dDetails.shouldPan, false);
  assert.equal(dDetails.reason, 'details_open');

  // Center button / mode change forces recenter even if paused & same coords
  const dRecenter = decideMapFollow({
    targetLat: 47.6414,
    targetLon: -122.1401,
    lastFollowedLat: 47.6414,
    lastFollowedLon: -122.1401,
    isPaused: true,
    forceRecenter: true,
  });
  assert.equal(dRecenter.shouldPan, true);
  assert.equal(dRecenter.reason, 'recenter');

  // Zoom limits
  assert.equal(MAP_MAX_ZOOM, 22);
  assert.equal(TILE_SOURCES.street.maxNativeZoom, 19);
  assert.equal(TILE_SOURCES.satellite.maxNativeZoom, 18);
  assert.equal(TILE_SOURCES.terrain.maxNativeZoom, 13);
}

// --- Icon caching tests ---
{
  clearIconCaches();
  let calls = 0;
  const mockFactory = (opts) => {
    calls += 1;
    return { ...opts, _id: calls };
  };

  assert.equal(roundHeading5(12), 10);
  assert.equal(roundHeading5(13), 15);
  assert.equal(roundHeading5(359), 0);

  const a1 = getDroneIcon('#10B981', 12, true, mockFactory);
  const a2 = getDroneIcon('#10B981', 11, true, mockFactory); // rounds to same 10 deg
  assert.strictEqual(a1, a2);
  assert.equal(calls, 1);

  const b1 = getDroneIcon('#10B981', 16, true, mockFactory); // rounds to 15 deg
  assert.notStrictEqual(a1, b1);
  assert.equal(calls, 2);

  const c1 = getDroneIcon('#10B981', 12, false, mockFactory); // different armed state
  assert.notStrictEqual(a1, c1);
  assert.equal(calls, 3);

  const g1 = getGarbageIcon(0.85, false, 'CONFIRMED', mockFactory);
  const g2 = getGarbageIcon(0.75, false, 'CONFIRMED', mockFactory); // same red bucket
  assert.strictEqual(g1, g2);
  assert.equal(calls, 4);
  assert.deepEqual(g1.iconSize, [44, 44]);

  const gProv = getGarbageIcon(0.85, false, 'PROVISIONAL', mockFactory);
  assert.notStrictEqual(g1, gProv);
  assert.equal(calls, 5);

  const gSynth = getGarbageIcon(0.85, true, 'CONFIRMED', mockFactory);
  assert.notStrictEqual(g1, gSynth);
  assert.equal(calls, 6);
}

console.log('map_ui tests passed');
