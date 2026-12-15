import io
import json
import socket
import unittest
import urllib.error
from email.message import Message

from app.services.football_api import (AUTH, INVALID, NETWORK, NOT_CONFIGURED, RATE_LIMIT, SERVER, TIMEOUT,
                                       ApiError, FootballDataClient)


class FakeResponse(io.BytesIO):
    def __enter__(self):
        return self

    def __exit__(self, *a):
        self.close()


def http_error(code, body=b"{}", headers=None):
    msg = Message()
    for k, v in (headers or {}).items():
        msg[k] = v
    return urllib.error.HTTPError("https://api.test/v4/matches", code, "err", msg, io.BytesIO(body))


class Clock:
    def __init__(self):
        self.t = 1000.0

    def __call__(self):
        return self.t

    def sleep(self, s):
        self.t += s


def client_with(responses, key="secret-key", limit=10):
    seen = []
    clock = Clock()

    def opener(req, timeout):
        seen.append(req)
        r = responses.pop(0)
        if isinstance(r, Exception):
            raise r
        return FakeResponse(json.dumps(r).encode() if not isinstance(r, bytes) else r)

    c = FootballDataClient("https://api.test/v4", key, limit, opener=opener, sleep=clock.sleep, clock=clock)
    return c, seen, clock


class FootballApiTests(unittest.TestCase):
    def test_sends_token_header_not_in_url(self):
        c, seen, _ = client_with([{"matches": []}])
        c.get_matches()
        self.assertEqual(seen[0].get_header("X-auth-token"), "secret-key")
        self.assertNotIn("secret-key", seen[0].full_url)
        self.assertEqual(seen[0].full_url, "https://api.test/v4/matches")

    def test_date_params(self):
        from datetime import date
        c, seen, _ = client_with([{"matches": []}])
        c.get_matches(date(2026, 12, 12), date(2026, 12, 21))
        self.assertIn("dateFrom=2026-12-12", seen[0].full_url)
        self.assertIn("dateTo=2026-12-21", seen[0].full_url)

    def test_not_configured(self):
        c, _, _ = client_with([], key="")
        with self.assertRaises(ApiError) as cm:
            c.get_matches()
        self.assertEqual(cm.exception.kind, NOT_CONFIGURED)

    def test_error_classification(self):
        cases = [
            (http_error(401), AUTH), (http_error(403), AUTH), (http_error(503), SERVER),
            (urllib.error.URLError("dns failure"), NETWORK), (socket.timeout(), TIMEOUT),
            (b"<html>not json", INVALID), ({"no_matches": True}, INVALID),
        ]
        for response, kind in cases:
            c, _, _ = client_with([response])
            with self.subTest(kind=kind), self.assertRaises(ApiError) as cm:
                c.get_matches(retry=False)
            self.assertEqual(cm.exception.kind, kind)

    def test_429_sets_block_from_reset_header(self):
        c, _, clock = client_with([http_error(429, headers={"X-RequestCounter-Reset": "42"})])
        with self.assertRaises(ApiError) as cm:
            c.get_matches(retry=False)
        self.assertEqual(cm.exception.kind, RATE_LIMIT)
        self.assertEqual(c.blocked_until, clock.t + 42)
        with self.assertRaises(ApiError) as cm:  # next non-waiting call refused locally
            c.get_matches(retry=False, wait=False)
        self.assertEqual(cm.exception.kind, RATE_LIMIT)

    def test_retries_network_errors_with_backoff(self):
        c, seen, clock = client_with([urllib.error.URLError("down"), http_error(500), {"matches": []}])
        start = clock.t
        c.get_matches()
        self.assertEqual(len(seen), 3)
        self.assertEqual(clock.t - start, 1 + 2)  # exponential backoff 1s, 2s

    def test_auth_errors_not_retried(self):
        c, seen, _ = client_with([http_error(403), {"matches": []}])
        with self.assertRaises(ApiError):
            c.get_matches()
        self.assertEqual(len(seen), 1)

    def test_local_rate_limit(self):
        c, seen, clock = client_with([{"matches": []}] * 3, limit=2)
        c.get_matches(retry=False, wait=False)
        c.get_matches(retry=False, wait=False)
        with self.assertRaises(ApiError) as cm:
            c.get_matches(retry=False, wait=False)
        self.assertEqual(cm.exception.kind, RATE_LIMIT)
        clock.t += 61
        c.get_matches(retry=False, wait=False)
        self.assertEqual(len(seen), 3)


if __name__ == "__main__":
    unittest.main()
