import React from 'react';
import { Marker } from 'react-leaflet';
import L from 'leaflet';
import { LifecycleState } from '../utils/garbage';
import { getGarbageIcon } from '../utils/mapIcons';

export default function GarbageLayer({
  garbage = {},
  showConfirmed = true,
  showProvisional = true,
  onSelectGarbage,
}) {
  const items = Object.values(garbage).filter((item) => {
    if (!item || !Number.isFinite(item.lat) || !Number.isFinite(item.lon)) return false;
    const isProv = item.lifecycle_state === LifecycleState.PROVISIONAL;
    if (isProv && !showProvisional) return false;
    if (!isProv && !showConfirmed) return false;
    return true;
  });

  return (
    <>
      {items.map((item) => {
        const icon = getGarbageIcon(item.confidence, item.synthetic, item.lifecycle_state, L.divIcon);
        return (
          <Marker
            key={item.id}
            position={[item.lat, item.lon]}
            icon={icon}
            eventHandlers={{
              click: () => onSelectGarbage?.(item.id),
            }}
          />
        );
      })}
    </>
  );
}
