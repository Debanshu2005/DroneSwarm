import React, { useState } from 'react';
import { createPortal } from 'react-dom';
import { X, Video } from 'lucide-react';
import CameraStill from './CameraStill';
import { LifecycleState } from '../utils/garbage';
import './MarkerDetailsSheet.css';

function DetectionPhotos({ refs = {}, manager }) {
  const views = Object.entries(refs || {}).filter(([, trackId]) => typeof trackId === 'string' && trackId);
  const [selected, setSelected] = useState(null);
  if (!views.length) return <div className="camera-still-caption">No detection photo for this marker.</div>;
  const [droneId, trackId] = views.find(([id]) => id === selected) || views[0];
  return (
    <>
      {views.length > 1 && (
        <label className="camera-source-select">
          Camera view
          <select value={droneId} onChange={event => setSelected(event.target.value)}>
            {views.map(([id]) => <option key={id} value={id}>{id}</option>)}
          </select>
        </label>
      )}
      <CameraStill key={`${droneId}:${trackId}`} manager={manager} droneId={droneId} trackId={trackId} />
    </>
  );
}

export default function MarkerDetailsSheet({
  selectedMarker,
  drones = {},
  garbage = {},
  wsManager,
  onClose,
  onDismissGarbage,
  flightControlMode = false,
  onShowInLiveWindow,
}) {
  if (!selectedMarker) return null;

  let title = '';
  let headerBadges = null;
  let body = null;

  if (selectedMarker.kind === 'garbage') {
    const item = garbage?.[selectedMarker.id];
    if (!item) return null;
    const isProvisional = item.lifecycle_state === LifecycleState.PROVISIONAL;
    const confPct = Math.round((item.confidence || 0) * 100);
    const firstSeenStr = item.firstSeen ? new Date(item.firstSeen).toLocaleTimeString() : 'N/A';
    const lastSeenStr = item.lastSeen ? new Date(item.lastSeen).toLocaleTimeString() : 'N/A';
    const seenByDrones = item.seenBy && item.seenBy.length > 0 ? item.seenBy.join(', ') : item.reportingDrone;

    title = item.id;
    headerBadges = (
      <div className="marker-sheet-badges">
        {isProvisional ? (
          <span className="marker-badge provisional">UNCONFIRMED</span>
        ) : (
          <span className="marker-badge confirmed">CONFIRMED</span>
        )}
        {item.synthetic && <span className="marker-badge synthetic">SYNTHETIC</span>}
      </div>
    );

    body = (
      <>
        <div className="marker-sheet-grid">
          <div><strong>Status:</strong> {item.lifecycle_state || 'CONFIRMED'}</div>
          <div><strong>Label:</strong> {item.label || 'rubbish'}</div>
          <div><strong>Confidence:</strong> {confPct}%</div>
          <div><strong>Times Seen:</strong> {item.hits || 1}</div>
          <div><strong>Reporting Drone:</strong> {item.reportingDrone}</div>
          {item.seenBy && item.seenBy.length > 0 && (
            <div><strong>Observed by:</strong> {seenByDrones}</div>
          )}
          {item.confirmation_method && (
            <div><strong>Confirmation Method:</strong> {item.confirmation_method}</div>
          )}
          <div><strong>First Seen:</strong> {firstSeenStr}</div>
          <div><strong>Last Seen:</strong> {lastSeenStr}</div>
          <div>
            <strong>Coords:</strong>{' '}
            {Number.isFinite(item.lat) && Number.isFinite(item.lon)
              ? `${item.lat.toFixed(6)}, ${item.lon.toFixed(6)}`
              : 'N/A'}
          </div>
        </div>

        {isProvisional && (
          <div className="marker-sheet-provisional-note">
            <strong>Provisional:</strong> {item.provisional_reason || 'Single-drone candidate'}. Independent confirmation pending.
          </div>
        )}

        <DetectionPhotos refs={item.cameraRefs} manager={wsManager} />

        {onDismissGarbage && (
          <button
            type="button"
            className="marker-sheet-dismiss-btn"
            onClick={() => onDismissGarbage(item.id)}
          >
            Dismiss (false positive)
          </button>
        )}
      </>
    );
  } else if (selectedMarker.kind === 'drone') {
    const drone = drones?.[selectedMarker.id];
    if (!drone) return null;
    const t = drone.telemetry || {};
    const freshnessText = drone.freshness || (drone.status === 'OFFLINE' ? 'OFFLINE' : 'LIVE');
    const isStale = freshnessText === 'STALE' || drone.status === 'DEGRADED';

    title = `${drone.id}${isStale ? ' (STALE)' : ''}`;
    body = (
      <>
        <div className="marker-sheet-grid">
          <div><strong>Status:</strong> {isStale ? 'STALE TELEMETRY' : (drone.status || 'UNKNOWN')}</div>
          <div><strong>GPS:</strong> {freshnessText} ({t.gps_valid ? '3D FIX' : 'NO FIX'})</div>
          <div><strong>Satellites:</strong> {t.satellites != null ? t.satellites : '--'}</div>
          <div><strong>HDOP:</strong> {t.hdop != null && Number.isFinite(t.hdop) ? t.hdop.toFixed(1) : '--'}</div>
          <div><strong>Alt:</strong> {t.altitude != null ? `${t.altitude.toFixed(1)}m` : '--'}</div>
          <div><strong>Spd:</strong> {t.ground_speed != null ? `${t.ground_speed.toFixed(1)}m/s` : '--'}</div>
          <div><strong>Heading:</strong> {t.heading != null ? `${t.heading}°` : '--'}</div>
          <div><strong>Mode:</strong> {t.flight_mode || '--'}</div>
        </div>

        {flightControlMode ? (
          <div className="marker-sheet-fc-camera">
            <CameraStill
              manager={wsManager}
              droneId={drone.id}
              allowPreview={false}
            />
            {onShowInLiveWindow && (
              <button
                type="button"
                className="marker-sheet-live-btn"
                onClick={() => onShowInLiveWindow(drone.id)}
              >
                <Video size={14} /> Show in live window
              </button>
            )}
          </div>
        ) : (
          <CameraStill manager={wsManager} droneId={drone.id} />
        )}
      </>
    );
  } else {
    return null;
  }

  return createPortal(
    <div
      className={`marker-sheet-portal ${flightControlMode ? 'flight-control-mode' : 'map-view-mode'}`}
      role="dialog"
      aria-label={`Details for ${title}`}
    >
      <div className="marker-sheet-card">
        <div className="marker-sheet-header">
          <div className="marker-sheet-title-wrap">
            <span className="marker-sheet-title">{title}</span>
            {headerBadges}
          </div>
          <button
            type="button"
            className="marker-sheet-close"
            aria-label="Close marker details"
            onClick={onClose}
          >
            <X size={18} />
          </button>
        </div>
        <div className="marker-sheet-body">
          {body}
        </div>
      </div>
    </div>,
    document.body
  );
}
