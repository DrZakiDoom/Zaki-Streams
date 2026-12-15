"""Headless .m3u8 stream fetcher and local HLS proxy for the match stream player."""
from __future__ import annotations

import base64
import contextlib
import difflib
import importlib
import io
import ipaddress
import logging
import os
import re
import secrets
import sys
import threading
import time
import unicodedata
import urllib.error
import urllib.parse
import urllib.request
from types import SimpleNamespace

log = logging.getLogger(__name__)

_URI_ATTR_RE = re.compile(r'URI="([^"]+)"')
_SLUG_VS_RE = re.compile(r"/football/\d+-(.+?)-vs-(.+?)\.html", re.I)
_STOP_SUFFIXES = {"fc", "cf", "sc", "sfc", "afc", "ac", "bc", "fk", "sk"}
_SESSION_TTL = 1800  # 30 minutes
_INDEX_CACHE_TTL = 180  # 3 minutes
_index_lock = threading.Lock()
_fetch_lock = threading.Lock()
_index_cache: dict = {"at": 0.0, "links": []}


def _norm_team(name: str | None) -> str:
    if not name:
        return ""
    text = unicodedata.normalize("NFKD", name).encode("ascii", "ignore").decode().lower()
    words = [w for w in re.findall(r"[a-z0-9]+", text) if w not in _STOP_SUFFIXES]
    return "".join(words)


def _best_sim(candidates: list[str], target: str) -> float:
    t = _norm_team(target)
    if not t:
        return 0.0
    best = 0.0
    for c in candidates:
        nc = _norm_team(c)
        if not nc:
            continue
        if nc == t or nc in t or t in nc:
            best = max(best, 0.96 if nc != t else 1.0)
        else:
            best = max(best, difflib.SequenceMatcher(None, nc, t).ratio())
    return best


def fetch_808fubo_links() -> list[str]:
    """Load https://www.808fubo30.com/football.html headlessly and return all match URLs."""
    now = time.monotonic()
    with _index_lock:
        if _index_cache["links"] and now - _index_cache["at"] < _INDEX_CACHE_TTL:
            return list(_index_cache["links"])

    sync_playwright = importlib.import_module("playwright.sync_api").sync_playwright
    urls: list[str] = []
    with sync_playwright() as p:
        browser = p.chromium.launch(headless=True)
        try:
            page = browser.new_page()
            page.goto("https://www.808fubo30.com/football.html", wait_until="domcontentloaded", timeout=30_000)
            try:
                page.wait_for_selector('a[href*="/football/"]', timeout=10_000)
            except Exception:
                pass
            page.wait_for_timeout(1500)
            raw = page.evaluate(
                """() => Array.from(document.querySelectorAll('a[href*="/football/"]')).map(a => a.href)"""
            )
            seen = set()
            for u in raw or []:
                if isinstance(u, str) and u not in seen and _SLUG_VS_RE.search(u):
                    seen.add(u)
                    urls.append(u)
        finally:
            browser.close()

    with _index_lock:
        if urls:
            _index_cache["at"] = time.monotonic()
            _index_cache["links"] = urls
    return urls


def find_808fubo_match_url(home_name: str, away_name: str,
                           home_short: str | None = None, away_short: str | None = None,
                           links: list[str] | None = None) -> str | None:
    """Find the best matching 808fubo30.com match page URL for the given teams."""
    candidates = links if links is not None else fetch_808fubo_links()
    home_names = [n for n in (home_name, home_short) if n]
    away_names = [n for n in (away_name, away_short) if n]
    best_url = None
    best_score = 0.0
    for url in candidates:
        m = _SLUG_VS_RE.search(url)
        if not m:
            continue
        slug_home, slug_away = m.group(1), m.group(2)
        hs = _best_sim(home_names, slug_home)
        as_ = _best_sim(away_names, slug_away)
        if hs >= 0.65 and as_ >= 0.65 and (hs + as_) > best_score:
            best_score = hs + as_
            best_url = url
    return best_url


def _validate_http_url(url: str) -> str:
    url = (url or "").strip()
    if not url:
        raise ValueError("Please enter a stream page URL.")
    parsed = urllib.parse.urlparse(url)
    if parsed.scheme not in ("http", "https") or not parsed.hostname:
        raise ValueError("URL must start with http:// or https://.")
    host = parsed.hostname.lower()
    if host in ("localhost", "127.0.0.1", "::1") or host.endswith(".local"):
        raise ValueError("Localhost URLs are not allowed.")
    try:
        ip = ipaddress.ip_address(host)
        if ip.is_private or ip.is_loopback or ip.is_link_local or ip.is_reserved:
            raise ValueError("Private network URLs are not allowed.")
    except ValueError as exc:
        if "not allowed" in str(exc):
            raise
    return url


def _b64_encode(url: str) -> str:
    return base64.urlsafe_b64encode(url.encode("utf-8")).decode("ascii").rstrip("=")


def _b64_decode(token: str) -> str:
    pad = "=" * (-len(token) % 4)
    return base64.urlsafe_b64decode(token + pad).decode("utf-8")


class HlsSessionStore:
    """Thread-safe in-memory store for captured HLS stream headers."""

    def __init__(self, ttl: int = _SESSION_TTL):
        self._ttl = ttl
        self._lock = threading.Lock()
        self._items: dict[str, dict] = {}

    def put(self, info: dict) -> str:
        key = secrets.token_urlsafe(16)
        now = time.monotonic()
        with self._lock:
            self._prune(now)
            self._items[key] = {**info, "expires_at": now + self._ttl}
        return key

    def get(self, key: str) -> dict | None:
        now = time.monotonic()
        with self._lock:
            item = self._items.get(key)
            if item is None or item["expires_at"] <= now:
                self._items.pop(key, None)
                return None
            return dict(item)

    def _prune(self, now: float) -> None:
        expired = [k for k, v in self._items.items() if v["expires_at"] <= now]
        for k in expired:
            self._items.pop(k, None)


def fetch_m3u8_headless(page_url: str, wait: int = 20, allow_captcha_gui: bool = True) -> dict:
    """Run m3u8_fetcher headlessly; if a CAPTCHA appears on a desktop, open a visible window for the user to solve it."""
    clean_url = _validate_http_url(page_url)

    sync_playwright = importlib.import_module("playwright.sync_api").sync_playwright
    import m3u8_fetcher

    args = SimpleNamespace(
        url=clean_url,
        wait=max(5, min(int(wait), 45)),
        first=True,
        allow_popups=False,
        no_gui=not allow_captcha_gui,
        captcha_timeout=180,
        profile=m3u8_fetcher.PROFILE_DIR,
    )
    sniffer = m3u8_fetcher.Sniffer()
    has_display = sys.platform == "win32" or bool(os.environ.get("DISPLAY") or os.environ.get("WAYLAND_DISPLAY"))
    with _fetch_lock, contextlib.redirect_stdout(io.StringIO()):
        with sync_playwright() as p:
            outcome = m3u8_fetcher.run_session(p, args, sniffer, headless=True, solve_captcha=False)
            if outcome == "captcha" and allow_captcha_gui and has_display:
                outcome = m3u8_fetcher.run_session(p, args, sniffer, headless=False, solve_captcha=True)

    if outcome == "captcha":
        return {"ok": False, "error": "The source page showed a CAPTCHA that was not solved in time."}

    order = {"request": 0, "content-type": 1, "embedded": 2}
    results = sorted(sniffer.found.values(), key=lambda v: order.get(v["source"], 9))
    if not results:
        return {"ok": False, "error": "No .m3u8 stream was detected on that page."}

    chosen = results[0]
    chosen_status = "unverified"
    for candidate in results:
        status = m3u8_fetcher.verify(candidate)
        if not status.startswith(("error:", "not-a-playlist")):
            chosen = candidate
            chosen_status = status
            break
        chosen_status = status

    return {
        "ok": True,
        "info": chosen,
        "status": chosen_status,
    }


def rewrite_playlist(text: str, base_url: str, stream_key: str) -> str:
    """Rewrite relative/absolute URIs in an M3U8 playlist to route through our local proxy."""
    def proxy_for(raw_uri: str) -> str:
        abs_url = urllib.parse.urljoin(base_url, raw_uri.strip())
        return f"/api/hls/{stream_key}/seg?u={urllib.parse.quote(_b64_encode(abs_url), safe='')}"

    out = []
    for line in text.splitlines():
        stripped = line.strip()
        if not stripped:
            out.append(line)
        elif stripped.startswith("#"):
            out.append(_URI_ATTR_RE.sub(lambda m: f'URI="{proxy_for(m.group(1))}"', line))
        else:
            out.append(proxy_for(stripped))
    return "\n".join(out) + ("\n" if text.endswith("\n") else "")


def fetch_proxied(session_info: dict, stream_key: str, encoded_target: str | None = None,
                  timeout: float = 15.0) -> tuple[bytes, str, int]:
    """Fetch a playlist or media segment with the captured headers."""
    target_url = _b64_decode(encoded_target) if encoded_target else session_info["url"]
    _validate_http_url(target_url)

    headers = {"User-Agent": session_info.get("user_agent") or "Mozilla/5.0"}
    if session_info.get("referer"):
        headers["Referer"] = session_info["referer"]
    if session_info.get("origin"):
        headers["Origin"] = session_info["origin"]

    req = urllib.request.Request(target_url, headers=headers)
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        data = resp.read()
        final_url = resp.geturl() or target_url
        ctype = (resp.headers.get("Content-Type") or "application/octet-stream").split(";")[0].strip()

    is_m3u8 = (
        "mpegurl" in ctype.lower()
        or target_url.lower().split("?", 1)[0].endswith(".m3u8")
        or data.lstrip()[:7] == b"#EXTM3U"
    )
    if is_m3u8:
        text = data.decode("utf-8", "replace")
        rewritten = rewrite_playlist(text, final_url, stream_key)
        return rewritten.encode("utf-8"), "application/vnd.apple.mpegurl", 200

    return data, ctype or "video/mp2t", 200
