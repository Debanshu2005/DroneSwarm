import React, { useCallback, useEffect, useRef, useState } from 'react';
import { requestCameraPhoto, startCameraPreview } from '../utils/cameraPhotos';
import './CameraStill.css';

export default function CameraStill({ manager, droneId, trackId = null, allowPreview = true }) {
  const [photo, setPhoto] = useState(null);
  const [status, setStatus] = useState('idle');
  const [streaming, setStreaming] = useState(false);
  const request = useRef(null);
  const preview = useRef(null);

  const load = useCallback(async (refresh = false) => {
    request.current?.abort();
    const controller = new AbortController();
    request.current = controller;
    setStatus('loading');
    const result = await requestCameraPhoto(manager, droneId, trackId, { signal: controller.signal, refresh });
    if (controller.signal.aborted) return;
    if (result) setPhoto(result);
    setStatus(result ? 'ready' : 'unavailable');
  }, [manager, droneId, trackId]);

  useEffect(() => {
    setPhoto(null);
    setStatus('idle');
    setStreaming(false);
    if (trackId) void load();
    const pauseWhenHidden = () => {
      if (document.hidden) preview.current?.();
    };
    document.addEventListener('visibilitychange', pauseWhenHidden);
    return () => {
      document.removeEventListener('visibilitychange', pauseWhenHidden);
      request.current?.abort();
      const stop = preview.current;
      preview.current = null;
      stop?.();
    };
  }, [load, trackId]);

  const togglePreview = () => {
    if (preview.current) {
      preview.current();
      return;
    }
    request.current?.abort();
    setStreaming(true);
    setStatus('loading');
    const stop = startCameraPreview(manager, droneId, {
      onFrame: image => {
        setPhoto(image);
        setStatus('ready');
      },
      onStop: unavailable => {
        if (preview.current !== stop) return;
        preview.current = null;
        setStreaming(false);
        setStatus(unavailable ? 'preview-unavailable' : 'idle');
      },
    });
    preview.current = stop;
  };

  return (
    <section className="camera-still" aria-label={trackId ? 'Detection photo' : 'Drone camera'}>
      {photo && (
        <>
          <img src={photo.src} alt={(trackId ? 'Detection from ' : 'Camera view from ') + droneId} />
          <div className="camera-still-caption">
            {droneId}
            {photo.capturedAt ? ' · ' + new Date(photo.capturedAt).toLocaleTimeString() : ''}
            {Number.isFinite(photo.confidence) ? ' · ' + Math.round(photo.confidence * 100) + '% confidence' : ''}
          </div>
        </>
      )}
      {status === 'loading' && <div role="status">Loading camera image…</div>}
      {status === 'unavailable' && <div role="status">{trackId ? 'Detection photo unavailable.' : 'Camera unavailable.'}</div>}
      {status === 'preview-unavailable' && <div role="status">Preview stopped. Camera unavailable.</div>}
      <div className="camera-still-actions">
        {(!trackId || status === 'unavailable') && (
          <button type="button" className="camera-still-button" disabled={streaming || status === 'loading'} onClick={() => void load(true)}>
            {trackId ? 'Retry photo' : 'Refresh camera'}
          </button>
        )}
        {!trackId && allowPreview && (
          <button type="button" className="camera-still-button" onClick={togglePreview}>
            {streaming ? 'Stop preview' : 'Start preview'}
          </button>
        )}
      </div>
    </section>
  );
}
