"""football-data.org v4 client (blueprint 6.1 and Part 12).

Only GET /v4/matches is used for now. The API key is sent as the X-Auth-Token
header and never appears in URLs, logs or error messages.
"""
from __future__ import annotations

import json
import logging
import socket
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from collections import deque
from datetime import date

log = logging.getLogger(__name__)

# Error kinds (blueprint Part 12)
NETWORK = "NETWORK_ERROR"
AUTH = "AUTHENTICATION_ERROR"
RATE_LIMIT = "RATE_LIMIT_ERROR"
INVALID = "INVALID_RESPONSE"
SERVER = "SERVER_ERROR"
TIMEOUT = "TIMEOUT"
CLIENT = "CLIENT_ERROR"
NOT_CONFIGURED = "NOT_CONFIGURED"

RETRYABLE = (NETWORK, TIMEOUT, SERVER)


class ApiError(Exception):
    def __init__(self, kind: str, message: str, status: int | None = None, retry_after: float | None = None):
        super().__init__(message)
        self.kind = kind
        self.status = status
        self.retry_after = retry_after

    def __str__(self) -> str:  # pragma: no cover - formatting only
        return f"{self.kind}: {self.args[0]}"


class FootballDataClient:
    def __init__(self, base_url: str, api_key: str, rate_limit_per_minute: int = 10, timeout: float = 15,
                 opener=None, sleep=time.sleep, clock=time.monotonic):
        self.base_url = base_url.rstrip("/")
        self._api_key = api_key
        self.rate_limit = rate_limit_per_minute
        self.timeout = timeout
        self._opener = opener or urllib.request.urlopen
        self._sleep = sleep
        self._clock = clock
        self._calls: deque[float] = deque()
        self._lock = threading.Lock()
        self.blocked_until = 0.0

    @property
    def configured(self) -> bool:
        return bool(self._api_key)

    # -- rate limiting -------------------------------------------------
    def requests_in_window(self) -> int:
        with self._lock:
            now = self._clock()
            return sum(1 for t in self._calls if now - t < 60)

    def _reserve_slot(self, wait: bool) -> None:
        while True:
            with self._lock:
                now = self._clock()
                if now < self.blocked_until:
                    delay = self.blocked_until - now
                else:
                    while self._calls and now - self._calls[0] >= 60:
                        self._calls.popleft()
                    if len(self._calls) < self.rate_limit:
                        self._calls.append(now)
                        return
                    delay = 60 - (now - self._calls[0])
            if not wait:
                raise ApiError(RATE_LIMIT, "Local request budget used up; try again shortly", retry_after=delay)
            log.info("Rate limit budget reached; waiting %.1fs", delay)
            self._sleep(delay + 0.05)

    # -- HTTP ------------------------------------------------------------
    def request(self, path: str, params: dict | None = None, wait: bool = True) -> dict:
        if not self.configured:
            raise ApiError(NOT_CONFIGURED, "FOOTBALL_DATA_API_KEY is not set")
        self._reserve_slot(wait)
        query = urllib.parse.urlencode({k: v for k, v in (params or {}).items() if v not in (None, "")})
        url = f"{self.base_url}{path}" + (f"?{query}" if query else "")
        req = urllib.request.Request(url, headers={
            "X-Auth-Token": self._api_key,
            "Accept": "application/json",
            "User-Agent": "football-platform/0.1",
        })
        try:
            with self._opener(req, timeout=self.timeout) as resp:
                body = resp.read()
        except urllib.error.HTTPError as exc:
            raise self._http_error(exc) from None
        except (socket.timeout, TimeoutError):
            raise ApiError(TIMEOUT, f"Request to {path} timed out") from None
        except urllib.error.URLError as exc:
            if isinstance(exc.reason, (socket.timeout, TimeoutError)):
                raise ApiError(TIMEOUT, f"Request to {path} timed out") from None
            raise ApiError(NETWORK, f"Network error: {exc.reason}") from None
        try:
            data = json.loads(body.decode("utf-8"))
        except (ValueError, UnicodeDecodeError):
            raise ApiError(INVALID, "Response was not valid JSON") from None
        if not isinstance(data, dict):
            raise ApiError(INVALID, "Unexpected response shape")
        return data

    def _http_error(self, exc: urllib.error.HTTPError) -> ApiError:
        status = exc.code
        message = f"HTTP {status}"
        try:
            payload = json.loads(exc.read().decode("utf-8"))
            if isinstance(payload, dict) and payload.get("message"):
                message = f"HTTP {status}: {str(payload['message'])[:200]}"
        except Exception:
            pass
        if status == 429:
            try:
                retry = float(exc.headers.get("X-RequestCounter-Reset") or 60)
            except (TypeError, ValueError):
                retry = 60.0
            with self._lock:
                self.blocked_until = self._clock() + retry
            return ApiError(RATE_LIMIT, message, status, retry_after=retry)
        if status in (401, 403):
            return ApiError(AUTH, message, status)
        if status >= 500:
            return ApiError(SERVER, message, status)
        return ApiError(CLIENT, message, status)

    def request_with_retry(self, path: str, params: dict | None = None, retries: int = 3,
                           base_delay: float = 1.0) -> dict:
        """Retry network/timeout/server errors with exponential backoff."""
        for attempt in range(retries + 1):
            try:
                return self.request(path, params, wait=True)
            except ApiError as exc:
                if exc.kind in RETRYABLE and attempt < retries:
                    delay = base_delay * (2 ** attempt)
                    log.warning("%s; retrying in %.0fs", exc, delay)
                    self._sleep(delay)
                    continue
                raise
        raise AssertionError("unreachable")

    # -- endpoints -------------------------------------------------------
    def get_matches(self, date_from: date | None = None, date_to: date | None = None,
                    retry: bool = True, wait: bool = True) -> dict:
        """GET /v4/matches. Without dates the API returns today's matches."""
        params = {
            "dateFrom": date_from.isoformat() if date_from else None,
            "dateTo": date_to.isoformat() if date_to else None,
        }
        data = self.request_with_retry("/matches", params) if retry else self.request("/matches", params, wait=wait)
        if not isinstance(data.get("matches"), list):
            raise ApiError(INVALID, "Response has no 'matches' list")
        return data

    def get_match(self, external_id: int, wait: bool = False) -> dict:
        """GET /v4/matches/{id}: one match with goals, bookings, substitutions,
        lineups and statistics when the subscription includes them."""
        data = self.request(f"/matches/{int(external_id)}", wait=wait)
        if data.get("id") != int(external_id):
            raise ApiError(INVALID, "Match response does not match the requested id")
        return data

    @staticmethod
    def _competition_path(code: str, resource: str) -> str:
        if not code or not code.isalnum():
            raise ApiError(CLIENT, f"Invalid competition code {code!r}")
        return f"/competitions/{urllib.parse.quote(code)}/{resource}"

    def get_standings(self, code: str, wait: bool = False) -> dict:
        """GET /v4/competitions/{code}/standings (current season)."""
        data = self.request(self._competition_path(code, "standings"), wait=wait)
        if not isinstance(data.get("standings"), list):
            raise ApiError(INVALID, "Response has no 'standings' list")
        return data

    def get_scorers(self, code: str, limit: int = 20, wait: bool = False) -> dict:
        """GET /v4/competitions/{code}/scorers (current season)."""
        data = self.request(self._competition_path(code, "scorers"), {"limit": limit}, wait=wait)
        if not isinstance(data.get("scorers"), list):
            raise ApiError(INVALID, "Response has no 'scorers' list")
        return data
