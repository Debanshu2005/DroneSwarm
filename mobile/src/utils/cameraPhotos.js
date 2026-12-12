const photoCache = new Map();
const CACHE_LIMIT = 24;
const PREVIEW_INTERVAL_MS = 420;
let stopActivePreview = null;

export function requestCameraPhoto(manager, droneId, trackId, { signal, refresh = false, relayUrl } = {}) {
  const cacheKey = JSON.stringify([droneId, trackId]);
  if (trackId && !refresh && photoCache.has(cacheKey)) {
    return Promise.resolve(photoCache.get(cacheKey));
  }
  if (signal?.aborted) return Promise.resolve(null);

  const connectedUrls = Object.entries(manager?.connections || {})
    .filter(([, connection]) => connection.connected)
    .map(([url]) => url);
  const urls = connectedUrls.includes(relayUrl) ? [relayUrl] : connectedUrls;
  if (!urls.length) return Promise.resolve(null);

  const requestId = globalThis.crypto?.randomUUID?.() || Date.now() + '-' + Math.random().toString(36).slice(2);
  return new Promise(resolve => {
    const pending = new Set(urls);
    let finished = false;
    const finish = (photo) => {
      if (finished) return;
      finished = true;
      clearTimeout(timeout);
      manager.unsubscribe('camera_photo_response', onResponse);
      signal?.removeEventListener('abort', onAbort);
      for (const url of pending) {
        try {
          manager.sendTo(url, { type: 'camera_photo_cancel', request_id: requestId });
        } catch { /* The relay may already be disconnected. */ }
      }
      resolve(photo);
    };
    const onAbort = () => finish(null);
    const onResponse = (msg, sourceUrl) => {
      if (msg.request_id !== requestId || !pending.delete(sourceUrl)) return;
      if (msg.status === 'ok' && typeof msg.jpeg === 'string' && msg.jpeg.length <= 160000 && /^[A-Za-z0-9+/]+={0,2}$/.test(msg.jpeg)) {
        const photo = {
          src: 'data:image/jpeg;base64,' + msg.jpeg,
          capturedAt: msg.captured_at_ms,
          confidence: msg.confidence,
          relayUrl: sourceUrl,
        };
        if (trackId) {
          photoCache.delete(cacheKey);
          photoCache.set(cacheKey, photo);
          if (photoCache.size > CACHE_LIMIT) photoCache.delete(photoCache.keys().next().value);
        }
        finish(photo);
      } else if (pending.size === 0) {
        finish(null);
      }
    };
    const timeout = setTimeout(onAbort, 4800);
    signal?.addEventListener('abort', onAbort, { once: true });
    manager.subscribe('camera_photo_response', onResponse);
    for (const url of urls) {
      try {
        if (manager.sendTo(url, { type: 'camera_photo_request', request_id: requestId, drone_id: droneId, track_id: trackId })) continue;
      } catch { /* The relay may have disconnected since the request started. */ }
      pending.delete(url);
    }
    if (!pending.size) finish(null);
  });
}

export function startCameraPreview(manager, droneId, { onFrame, onStop }) {
  stopActivePreview?.();
  const controller = new AbortController();
  let timer;
  let relayUrl;

  const stop = (unavailable = false) => {
    if (controller.signal.aborted) return;
    if (stopActivePreview === stop) stopActivePreview = null;
    controller.abort();
    clearTimeout(timer);
    onStop(unavailable);
  };
  const next = async () => {
    const started = performance.now();
    const photo = await requestCameraPhoto(manager, droneId, null, { signal: controller.signal, relayUrl });
    if (controller.signal.aborted) return;
    if (!photo) {
      stop(true);
      return;
    }
    relayUrl = photo.relayUrl;
    onFrame(photo);
    timer = setTimeout(next, Math.max(0, PREVIEW_INTERVAL_MS - (performance.now() - started)));
  };

  stopActivePreview = stop;
  void next();
  return stop;
}
