export const MAP_MAX_ZOOM = 22;

export const TILE_SOURCES = {
  street: {
    url: 'https://{s}.tile.openstreetmap.org/{z}/{x}/{y}.png',
    maxNativeZoom: 19,
  },
  satellite: {
    url: 'https://server.arcgisonline.com/ArcGIS/rest/services/World_Imagery/MapServer/tile/{z}/{y}/{x}',
    maxNativeZoom: 18,
  },
  terrain: {
    url: 'https://server.arcgisonline.com/ArcGIS/rest/services/World_Terrain_Base/MapServer/tile/{z}/{y}/{x}',
    maxNativeZoom: 13,
  },
};

/**
 * Pure decision function for map auto-follow behaviour.
 * Never moves the map during user pinch/zoom/drag, when paused, or while marker details are open,
 * unless a manual recenter/mode-change trigger is active.
 */
export function decideMapFollow({
  targetLat,
  targetLon,
  lastFollowedLat,
  lastFollowedLon,
  isUserInteracting = false,
  isPaused = false,
  isDetailsOpen = false,
  forceRecenter = false,
}) {
  if (!Number.isFinite(targetLat) || !Number.isFinite(targetLon)) {
    return {
      shouldPan: false,
      nextLat: lastFollowedLat ?? null,
      nextLon: lastFollowedLon ?? null,
      reason: 'invalid_target',
    };
  }

  if (isUserInteracting) {
    return {
      shouldPan: false,
      nextLat: lastFollowedLat ?? null,
      nextLon: lastFollowedLon ?? null,
      reason: 'user_interacting',
    };
  }

  if (forceRecenter) {
    return {
      shouldPan: true,
      nextLat: targetLat,
      nextLon: targetLon,
      reason: 'recenter',
    };
  }

  if (isPaused) {
    return {
      shouldPan: false,
      nextLat: lastFollowedLat ?? null,
      nextLon: lastFollowedLon ?? null,
      reason: 'paused',
    };
  }

  if (isDetailsOpen) {
    return {
      shouldPan: false,
      nextLat: lastFollowedLat ?? null,
      nextLon: lastFollowedLon ?? null,
      reason: 'details_open',
    };
  }

  if (lastFollowedLat === targetLat && lastFollowedLon === targetLon) {
    return {
      shouldPan: false,
      nextLat: targetLat,
      nextLon: targetLon,
      reason: 'unchanged',
    };
  }

  return {
    shouldPan: true,
    nextLat: targetLat,
    nextLon: targetLon,
    reason: 'follow',
  };
}
