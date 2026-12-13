import { useEffect, useRef } from 'react';
import { useMap, useMapEvents } from 'react-leaflet';
import { decideMapFollow } from '../utils/mapFollow';

export default function MapFollowController({
  center,
  paused,
  isDetailsOpen = false,
  recenterNonce = 0,
  onUserPause,
}) {
  const map = useMap();
  const isInteractingRef = useRef(false);
  const lastFollowedRef = useRef({ lat: null, lon: null });
  const lastHandledNonceRef = useRef(recenterNonce);

  useMapEvents({
    dragstart: () => {
      isInteractingRef.current = true;
      onUserPause?.();
    },
    dragend: () => {
      isInteractingRef.current = false;
    },
    zoomstart: () => {
      isInteractingRef.current = true;
      onUserPause?.();
    },
    zoomend: () => {
      isInteractingRef.current = false;
    },
  });

  const targetLat = Array.isArray(center) ? Number(center[0]) : NaN;
  const targetLon = Array.isArray(center) ? Number(center[1]) : NaN;

  useEffect(() => {
    const forceRecenter = recenterNonce !== lastHandledNonceRef.current;
    if (forceRecenter) {
      lastHandledNonceRef.current = recenterNonce;
    }

    const decision = decideMapFollow({
      targetLat,
      targetLon,
      lastFollowedLat: lastFollowedRef.current.lat,
      lastFollowedLon: lastFollowedRef.current.lon,
      isUserInteracting: isInteractingRef.current,
      isPaused: paused,
      isDetailsOpen,
      forceRecenter,
    });

    if (decision.shouldPan) {
      lastFollowedRef.current = { lat: decision.nextLat, lon: decision.nextLon };
      map.panTo([decision.nextLat, decision.nextLon], { animate: true });
    }
  }, [map, targetLat, targetLon, paused, isDetailsOpen, recenterNonce]);

  return null;
}
