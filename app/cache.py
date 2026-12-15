"""Small thread-safe in-memory TTL cache (free-tier friendly, no Redis needed)."""
from __future__ import annotations

import threading
import time
from typing import Any


class TTLCache:
    def __init__(self, clock=time.monotonic):
        self._data: dict[str, tuple[float, Any]] = {}
        self._lock = threading.Lock()
        self._clock = clock

    def get(self, key: str, default: Any = None) -> Any:
        with self._lock:
            item = self._data.get(key)
            if item is None:
                return default
            expires, value = item
            if expires < self._clock():
                del self._data[key]
                return default
            return value

    def set(self, key: str, value: Any, ttl: float) -> None:
        with self._lock:
            self._data[key] = (self._clock() + ttl, value)

    def invalidate_prefix(self, prefix: str) -> None:
        with self._lock:
            for key in [k for k in self._data if k.startswith(prefix)]:
                del self._data[key]

    def cleanup(self) -> int:
        now = self._clock()
        with self._lock:
            expired = [k for k, (exp, _) in self._data.items() if exp < now]
            for key in expired:
                del self._data[key]
        return len(expired)
