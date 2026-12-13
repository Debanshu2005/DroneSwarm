import { LifecycleState } from './garbage.js';

const droneIconCache = new Map();
const garbageIconCache = new Map();

export function getConfidenceColor(conf) {
  if (conf >= 0.7) return '#ef4444';
  if (conf >= 0.5) return '#f97316';
  return '#f59e0b';
}

export function roundHeading5(heading) {
  if (heading == null || heading === '') return 'none';
  const num = Number(heading);
  if (!Number.isFinite(num)) return 'none';
  return ((Math.round(num / 5) * 5) % 360 + 360) % 360;
}

export function getDroneIcon(color, heading, isArmed, iconFactory) {
  if (typeof iconFactory !== 'function') {
    throw new Error('getDroneIcon requires an iconFactory (e.g. L.divIcon)');
  }
  const rounded = roundHeading5(heading);
  const armed = Boolean(isArmed);
  const key = `${color}|${rounded}|${armed}`;
  const cached = droneIconCache.get(key);
  if (cached) return cached;

  const rotation = rounded !== 'none' ? `transform: rotate(${rounded}deg);` : '';
  const spinStyle = armed
    ? `<style>
    @keyframes prop-spin { 0% { transform: rotate(0deg); } 100% { transform: rotate(360deg); } }
    .spin { animation: prop-spin 0.2s linear infinite; }
  </style>`
    : '';
  const svg = `<svg width="32" height="32" viewBox="0 0 24 24" fill="none" xmlns="http://www.w3.org/2000/svg" style="${rotation} transform-origin: center;">
      ${spinStyle}
      <circle cx="12" cy="12" r="3" fill="${color}" stroke="white" stroke-width="1.5"/>
      <line x1="7" y1="7" x2="17" y2="17" stroke="${color}" stroke-width="2" stroke-linecap="round"/>
      <line x1="7" y1="17" x2="17" y2="7" stroke="${color}" stroke-width="2" stroke-linecap="round"/>
      <g style="transform-origin: 7px 7px;" class="${armed ? 'spin' : ''}">
         <circle cx="7" cy="7" r="2.5" fill="none" stroke="${color}" stroke-width="0.5"/>
         <line x1="4.5" y1="7" x2="9.5" y2="7" stroke="${color}" stroke-width="1.5"/>
      </g>
      <g style="transform-origin: 17px 7px;" class="${armed ? 'spin' : ''}">
         <circle cx="17" cy="7" r="2.5" fill="none" stroke="${color}" stroke-width="0.5"/>
         <line x1="14.5" y1="7" x2="19.5" y2="7" stroke="${color}" stroke-width="1.5"/>
      </g>
      <g style="transform-origin: 7px 17px;" class="${armed ? 'spin' : ''}">
         <circle cx="7" cy="17" r="2.5" fill="none" stroke="${color}" stroke-width="0.5"/>
         <line x1="4.5" y1="17" x2="9.5" y2="17" stroke="${color}" stroke-width="1.5"/>
      </g>
      <g style="transform-origin: 17px 17px;" class="${armed ? 'spin' : ''}">
         <circle cx="17" cy="17" r="2.5" fill="none" stroke="${color}" stroke-width="0.5"/>
         <line x1="14.5" y1="17" x2="19.5" y2="17" stroke="${color}" stroke-width="1.5"/>
      </g>
      <polygon points="12,2 14,6 10,6" fill="white" />
    </svg>`;

  const icon = iconFactory({
    html: svg,
    className: 'custom-drone-icon',
    iconSize: [32, 32],
    iconAnchor: [16, 16],
    popupAnchor: [0, -16],
  });
  if (droneIconCache.size >= 512) droneIconCache.clear();
  droneIconCache.set(key, icon);
  return icon;
}

export function getGarbageIcon(confidence, isSynthetic, lifecycleState, iconFactory) {
  if (typeof iconFactory !== 'function') {
    throw new Error('getGarbageIcon requires an iconFactory (e.g. L.divIcon)');
  }
  const isProvisional = lifecycleState === LifecycleState.PROVISIONAL;
  const color = isProvisional ? '#f59e0b' : getConfidenceColor(confidence);
  const synthetic = Boolean(isSynthetic);
  const key = `${color}|${isProvisional}|${synthetic}`;
  const cached = garbageIconCache.get(key);
  if (cached) return cached;

  let ringSvg = '';
  if (isProvisional) {
    ringSvg = `
      <circle cx="16" cy="16" r="15" fill="none" stroke="#f59e0b" stroke-width="2" stroke-dasharray="3,3" />
      <circle cx="16" cy="16" r="10" fill="#fef08a" stroke="#d97706" stroke-width="1.5" stroke-dasharray="2,2" fill-opacity="0.85" />
    `;
  } else if (synthetic) {
    ringSvg = `<circle cx="16" cy="16" r="14" fill="none" stroke="${color}" stroke-width="2" stroke-dasharray="3,3" />`;
  }

  const centerCircle = isProvisional
    ? ''
    : `<circle cx="16" cy="16" r="11" fill="${color}" stroke="#ffffff" stroke-width="1.5" />`;

  const iconColor = isProvisional ? '#92400e' : '#ffffff';

  // 44x44 tap target around the 32x32 visual marker
  const html = `
    <div style="width: 44px; height: 44px; display: flex; align-items: center; justify-content: center;">
      <div style="position: relative; width: 32px; height: 32px; display: flex; align-items: center; justify-content: center; ${isProvisional ? 'opacity: 0.90;' : ''}">
        <svg width="32" height="32" viewBox="0 0 32 32" style="position: absolute; top: 0; left: 0;">
          ${ringSvg}
          ${centerCircle}
        </svg>
        <svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="${iconColor}" stroke-width="2.2" stroke-linecap="round" stroke-linejoin="round" style="position: relative; z-index: 2;">
          <path d="M3 6h18"/>
          <path d="M19 6v14c0 1-1 2-2 2H7c-1 0-2-1-2-2V6"/>
          <path d="M8 6V4c0-1 1-2 2-2h4c1 0 2 1 2 2v2"/>
          <line x1="10" y1="11" x2="10" y2="17"/>
          <line x1="14" y1="11" x2="14" y2="17"/>
        </svg>
      </div>
    </div>
  `;

  const icon = iconFactory({
    html,
    className: `custom-garbage-marker ${isProvisional ? 'provisional-marker' : 'confirmed-marker'}`,
    iconSize: [44, 44],
    iconAnchor: [22, 22],
    popupAnchor: [0, -22],
  });
  if (garbageIconCache.size >= 128) garbageIconCache.clear();
  garbageIconCache.set(key, icon);
  return icon;
}

export function clearIconCaches() {
  droneIconCache.clear();
  garbageIconCache.clear();
}
