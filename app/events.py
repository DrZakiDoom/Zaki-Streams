"""In-process publish/subscribe for live updates (blueprint 6.3 / 11.3:
"NOTIFY CONNECTED FRONTEND CLIENTS OF CHANGES").

Each connected browser gets a bounded queue. A client that falls too far behind
gets its queue cleared and a single "resync" event, telling it to reload.
"""
from __future__ import annotations

import itertools
import queue
import threading


class EventBroker:
    def __init__(self, max_subscribers: int = 100, queue_size: int = 50):
        self.max_subscribers = max_subscribers
        self.queue_size = queue_size
        self._subs: set[queue.Queue] = set()
        self._lock = threading.Lock()
        self._ids = itertools.count(1)
        self.last_id = 0

    def subscribe(self) -> queue.Queue | None:
        """Returns a queue, or None when the subscriber limit is reached."""
        with self._lock:
            if len(self._subs) >= self.max_subscribers:
                return None
            q: queue.Queue = queue.Queue(maxsize=self.queue_size)
            self._subs.add(q)
            return q

    def unsubscribe(self, q: queue.Queue) -> None:
        with self._lock:
            self._subs.discard(q)

    @property
    def subscriber_count(self) -> int:
        with self._lock:
            return len(self._subs)

    def publish(self, event_type: str, data: dict) -> int:
        with self._lock:
            event_id = next(self._ids)
            self.last_id = event_id
            event = {"id": event_id, "type": event_type, "data": data}
            for q in self._subs:
                try:
                    q.put_nowait(event)
                except queue.Full:
                    _drain(q)
                    q.put_nowait({"id": event_id, "type": "resync", "data": {}})
        return event_id

    def close(self) -> None:
        """Ends every open stream (used on shutdown)."""
        with self._lock:
            for q in self._subs:
                _drain(q)
                q.put_nowait(None)
            self._subs.clear()


def _drain(q: queue.Queue) -> None:
    try:
        while True:
            q.get_nowait()
    except queue.Empty:
        pass
