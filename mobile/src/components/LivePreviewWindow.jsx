import React, { useCallback, useEffect, useRef, useState } from 'react';
import { Video, Maximize2, Minimize2, X, RotateCw } from 'lucide-react';
import { startCameraPreview } from '../utils/cameraPhotos';
import './LivePreviewWindow.css';

const STALE_TIMEOUT_MS = 2500;

export default function LivePreviewWindow({
  manager,
  droneId,
  open,
  onOpen,
  onClose,
}) {
  const [expanded, setExpanded] = useState(false);
  const [photo, setPhoto] = useState(null);
  const [status, setStatus] = useState('idle'); // 'idle' | 'loading' | 'live' | 'stale' | 'unavailable'
  const [retryNonce, setRetryNonce] = useState(0);
  const previewStopRef = useRef(null);
  const staleTimerRef = useRef(null);

  const clearStaleTimer = useCallback(() => {
    if (staleTimerRef.current) {
      clearTimeout(staleTimerRef.current);
      staleTimerRef.current = null;
    }
  }, []);

  const stopPreview = useCallback(() => {
    clearStaleTimer();
    const stop = previewStopRef.current;
    previewStopRef.current = null;
    stop?.();
  }, [clearStaleTimer]);

  // Follow active drone: clear previous frame & restart on droneId change or open/retry.
  useEffect(() => {
    setPhoto(null);
    if (!open || !droneId || !manager) {
      stopPreview();
      setStatus('idle');
      return;
    }

    let cancelled = false;
    setStatus('loading');

    const resetStaleWatch = () => {
      clearStaleTimer();
      staleTimerRef.current = setTimeout(() => {
        if (!cancelled) {
          setStatus((prev) => (prev === 'live' ? 'stale' : prev));
        }
      }, STALE_TIMEOUT_MS);
    };

    const stop = startCameraPreview(manager, droneId, {
      onFrame: (image) => {
        if (cancelled) return;
        setPhoto(image);
        setStatus('live');
        resetStaleWatch();
      },
      onStop: (unavailable) => {
        if (cancelled || previewStopRef.current !== stop) return;
        previewStopRef.current = null;
        clearStaleTimer();
        setStatus((prev) => {
          if (!unavailable && prev === 'idle') return 'idle';
          return unavailable ? 'stale' : prev;
        });
      },
    });
    previewStopRef.current = stop;

    const handleVisibility = () => {
      if (document.hidden) {
        stopPreview();
        onClose?.();
      }
    };
    document.addEventListener('visibilitychange', handleVisibility);

    return () => {
      cancelled = true;
      document.removeEventListener('visibilitychange', handleVisibility);
      clearStaleTimer();
      if (previewStopRef.current === stop) {
        previewStopRef.current = null;
      }
      stop?.();
    };
  }, [open, droneId, manager, retryNonce, clearStaleTimer, stopPreview, onClose]);

  const stopMapPropagation = (e) => {
    e.stopPropagation();
  };

  if (!open) {
    return (
      <button
        type="button"
        className="live-preview-fab"
        onClick={(e) => {
          e.stopPropagation();
          onOpen?.();
        }}
        onPointerDown={stopMapPropagation}
        onTouchStart={stopMapPropagation}
        onMouseDown={stopMapPropagation}
        onWheel={stopMapPropagation}
        aria-label="Open live camera preview"
      >
        <Video size={14} /> CAM
      </button>
    );
  }

  const frameTimeStr = photo?.capturedAt
    ? new Date(photo.capturedAt).toLocaleTimeString()
    : '--:--:--';

  return (
    <div
      className={`live-preview-window ${expanded ? 'expanded' : ''}`}
      onPointerDown={stopMapPropagation}
      onTouchStart={stopMapPropagation}
      onTouchMove={stopMapPropagation}
      onMouseDown={stopMapPropagation}
      onWheel={stopMapPropagation}
      onDoubleClick={stopMapPropagation}
      role="region"
      aria-label={`Live camera preview for ${droneId || 'drone'}`}
    >
      <div className="live-preview-header">
        <div className="live-preview-meta">
          <span className="live-preview-drone">{droneId || 'NO DRONE'}</span>
          <span className="live-preview-time">{frameTimeStr}</span>
          {status === 'stale' && <span className="live-preview-stale-badge">STALE</span>}
        </div>
        <div className="live-preview-actions">
          <button
            type="button"
            className="live-preview-icon-btn"
            aria-label={expanded ? 'Shrink preview' : 'Expand preview'}
            onClick={() => setExpanded((prev) => !prev)}
          >
            {expanded ? <Minimize2 size={13} /> : <Maximize2 size={13} />}
          </button>
          <button
            type="button"
            className="live-preview-icon-btn"
            aria-label="Close live preview"
            onClick={() => {
              stopPreview();
              onClose?.();
            }}
          >
            <X size={13} />
          </button>
        </div>
      </div>

      <div className="live-preview-body">
        {photo ? (
          <img
            src={photo.src}
            alt={`Live feed from ${droneId}`}
            className={`live-preview-img ${status === 'stale' ? 'is-stale' : ''}`}
          />
        ) : (
          <div className="live-preview-placeholder">
            {status === 'loading' ? 'Connecting camera...' : 'No frame'}
          </div>
        )}

        {status === 'stale' && (
          <div className="live-preview-stale-overlay">
            <span>Feed stale</span>
            <button
              type="button"
              className="live-preview-retry-btn"
              onClick={() => setRetryNonce((n) => n + 1)}
            >
              <RotateCw size={12} /> Retry
            </button>
          </div>
        )}
      </div>
    </div>
  );
}
