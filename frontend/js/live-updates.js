// One shared Server-Sent Events connection for live score pushes (Phase 4).
// When it can't connect, pages keep their own polling as a fallback.

const listeners = new Set();
const statusListeners = new Set();
let source = null;
let connected = false;
let retryTimer = null;

function setConnected(value) {
  if (connected === value) return;
  connected = value;
  statusListeners.forEach((fn) => fn(connected));
}

function emit(update) {
  listeners.forEach((fn) => {
    try { fn(update); } catch (err) { console.error(err); }
  });
}

export function startLiveUpdates() {
  if (source || !("EventSource" in window)) return;
  source = new EventSource("/api/live/stream");
  source.addEventListener("hello", () => setConnected(true));
  source.addEventListener("matches", (e) => {
    let data;
    try { data = JSON.parse(e.data); } catch { return; }
    emit({ type: "matches", changes: data.changes || [], liveCount: data.live_count });
  });
  source.addEventListener("standings", (e) => {
    let data;
    try { data = JSON.parse(e.data); } catch { return; }
    emit({ type: "standings", competitionId: data.competition_id, changes: [] });
  });
  // Fell behind: ask every page to reload everything.
  source.addEventListener("resync", () => emit({ type: "resync", changes: [] }));
  source.addEventListener("error", () => {
    setConnected(false);
    // The browser retries by itself unless the server refused (e.g. 503 at capacity).
    if (source.readyState === EventSource.CLOSED) {
      source = null;
      clearTimeout(retryTimer);
      retryTimer = setTimeout(startLiveUpdates, 60000);
    }
  });
}

/** Subscribe to pushed updates. Returns an unsubscribe function. */
export function onLiveUpdate(fn) {
  listeners.add(fn);
  return () => listeners.delete(fn);
}

export function onLiveStatus(fn) {
  statusListeners.add(fn);
  fn(connected);
  return () => statusListeners.delete(fn);
}

export const isLiveConnected = () => connected;
