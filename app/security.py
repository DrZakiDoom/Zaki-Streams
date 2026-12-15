"""Security helpers (blueprint Part 13): rate limiting, login lockout, CSRF, passwords, audit log."""
from __future__ import annotations

import hmac
import secrets
import threading
import time
from collections import defaultdict, deque

from flask import request, session
from werkzeug.security import check_password_hash, generate_password_hash

MIN_PASSWORD_LENGTH = 12
CSRF_COOKIE = "csrf_token"


class SlidingWindowLimiter:
    """At most `limit` hits per `window` seconds per key. limit 0 = unlimited."""

    def __init__(self, limit: int, window: float = 60.0, clock=time.monotonic, max_keys: int = 50_000):
        self.limit = limit
        self.window = window
        self._clock = clock
        self._hits: dict[str, deque] = defaultdict(deque)
        self._lock = threading.Lock()
        self._max_keys = max_keys

    def hit(self, key: str) -> float:
        """Records a hit. Returns 0 if allowed, else seconds until the next one is allowed."""
        if self.limit <= 0:
            return 0.0
        now = self._clock()
        with self._lock:
            if len(self._hits) > self._max_keys:  # memory guard against address floods
                self._hits.clear()
            q = self._hits[key]
            while q and q[0] <= now - self.window:
                q.popleft()
            if len(q) >= self.limit:
                return max(0.5, q[0] + self.window - now)
            q.append(now)
            return 0.0


class LoginGuard:
    """Locks an IP or a username for `lock_seconds` after `max_failures` failures."""

    def __init__(self, max_failures: int = 5, window: float = 900, lock_seconds: float = 900, clock=time.monotonic):
        self.max_failures = max_failures
        self.window = window
        self.lock_seconds = lock_seconds
        self._clock = clock
        self._failures: dict[str, deque] = defaultdict(deque)
        self._locked: dict[str, float] = {}
        self._lock = threading.Lock()

    def locked_for(self, *keys: str) -> float:
        now = self._clock()
        with self._lock:
            return max([self._locked.get(k, 0) - now for k in keys] + [0])

    def failure(self, *keys: str) -> None:
        now = self._clock()
        with self._lock:
            for k in keys:
                q = self._failures[k]
                q.append(now)
                while q and q[0] <= now - self.window:
                    q.popleft()
                if len(q) >= self.max_failures:
                    self._locked[k] = now + self.lock_seconds
                    q.clear()

    def success(self, *keys: str) -> None:
        with self._lock:
            for k in keys:
                self._failures.pop(k, None)
                self._locked.pop(k, None)


# -- passwords ------------------------------------------------------------------
def password_problem(password: str) -> str | None:
    if not isinstance(password, str) or len(password) < MIN_PASSWORD_LENGTH:
        return f"Password must be at least {MIN_PASSWORD_LENGTH} characters"
    if len(password) > 256:
        return "Password is too long"
    if len(set(password)) < 5:
        return "Password is too simple"
    return None


def hash_password(password: str) -> str:
    return generate_password_hash(password, method="scrypt")


# Spend the same time on unknown usernames, so response times don't reveal which accounts exist.
_DUMMY_HASH = generate_password_hash("not-a-real-password-placeholder", method="scrypt")


def verify_password(stored_hash: str | None, password: str) -> bool:
    if not stored_hash:
        check_password_hash(_DUMMY_HASH, password or "")
        return False
    return check_password_hash(stored_hash, password or "")


# -- CSRF (synchroniser token kept in the signed session, copied into a readable cookie) --
def csrf_token() -> str:
    token = session.get("csrf")
    if not token:
        token = secrets.token_urlsafe(32)
        session["csrf"] = token
    return token


def csrf_ok() -> bool:
    expected = session.get("csrf")
    supplied = request.headers.get("X-CSRF-Token", "")
    return bool(expected) and hmac.compare_digest(expected, supplied)


def client_ip() -> str:
    return request.remote_addr or "unknown"


def audit(conn, user_id: int | None, action: str, target: str | None = None, details: str | None = None) -> None:
    conn.execute("INSERT INTO admin_audit_log (user_id, action, target, details, ip) VALUES (?, ?, ?, ?, ?)",
                 (user_id, action, target, (details or "")[:1000] or None, client_ip()))
