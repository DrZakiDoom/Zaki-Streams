"""Authorised streaming (blueprint Part 5).

Rules this module enforces:
  * Only rows in stream_sources (added by an administrator with a licence /
    agreement reference) are ever played.
  * The stream URL never appears in page data or the public API. A visitor gets
    a short-lived signed token; /api/play/<token> re-checks everything and only
    then redirects the player to the broadcaster.
  * Region rules are enforced, never bypassed: if a stream is limited to some
    countries and the visitor's country can't be determined, access is denied.
"""
from __future__ import annotations

import ipaddress
import json
import logging
import socket
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timezone

from itsdangerous import BadSignature, SignatureExpired, URLSafeTimedSerializer

from ..config import LIVE_STATUSES
from ..db import utc_now

log = logging.getLogger(__name__)

STREAM_TYPES = ("HLS", "DASH", "EMBED")
CONTENT_KINDS = ("LIVE", "REPLAY")
STATUSES = ("ACTIVE", "DISABLED", "EXPIRED", "UNAVAILABLE")


class StreamDenied(Exception):
    """VALIDATE_STREAM_REQUEST failed. `code` tells the player what happened."""

    def __init__(self, code: str, message: str, status: int = 403):
        super().__init__(message)
        self.code = code
        self.status = status


# -- URL validation (admins add URLs; the server also HEAD-checks them) ----
def validate_stream_url(url: str, allow_insecure: bool = False, resolve: bool = True) -> str:
    """Returns the cleaned URL or raises ValueError. Blocks private/internal hosts (SSRF)."""
    url = (url or "").strip()
    parts = urllib.parse.urlsplit(url)
    allowed = ("https", "http") if allow_insecure else ("https",)
    if parts.scheme not in allowed:
        raise ValueError("Stream URL must start with https://")
    if not parts.hostname or parts.username or parts.password:
        raise ValueError("Stream URL must have a host and no embedded credentials")
    if len(url) > 2000:
        raise ValueError("Stream URL is too long")
    hosts = [parts.hostname]
    if resolve:
        try:
            hosts = [info[4][0] for info in socket.getaddrinfo(parts.hostname, parts.port or 443)]
        except socket.gaierror:
            raise ValueError("Stream host could not be resolved") from None
    for host in hosts:
        try:
            ip = ipaddress.ip_address(host)
        except ValueError:
            if parts.hostname.lower() in ("localhost",) or parts.hostname.lower().endswith(".local"):
                raise ValueError("Stream URL must point to a public host") from None
            continue
        if ip.is_private or ip.is_loopback or ip.is_link_local or ip.is_reserved or ip.is_multicast:
            raise ValueError("Stream URL must point to a public host")
    return url


def origin_of(url: str) -> str | None:
    parts = urllib.parse.urlsplit(url or "")
    if parts.scheme in ("http", "https") and parts.hostname:
        return f"{parts.scheme}://{parts.netloc.split('@')[-1]}"
    return None


def active_origins(conn) -> list[str]:
    """Origins of ACTIVE streams: added to the Content-Security-Policy so players may load them."""
    rows = conn.execute("SELECT DISTINCT authorized_stream_url FROM stream_sources "
                        "WHERE availability_status = 'ACTIVE'").fetchall()
    return sorted({o for (url,) in rows if (o := origin_of(url))})


# -- availability (5.1) ------------------------------------------------------
def _regions(raw) -> list[str] | None:
    if not raw:
        return None
    try:
        values = json.loads(raw)
    except ValueError:
        values = [v for v in str(raw).replace(";", ",").split(",")]
    codes = [str(v).strip().upper() for v in values if str(v).strip()]
    return codes or None


def region_allowed(stream, country: str | None) -> bool:
    regions = _regions(stream["region_restrictions"])
    if regions is None:
        return True
    return bool(country) and country.upper() in regions


def _expired(stream, now: str) -> bool:
    return bool(stream["expires_at"]) and stream["expires_at"] <= now


def kind_for_status(status: str) -> str | None:
    if status in LIVE_STATUSES:
        return "LIVE"
    if status == "COMPLETED":
        return "REPLAY"
    return None


def list_playable(conn, match_id: int, match_status: str, country: str | None) -> dict:
    """CHECK_STREAM_AVAILABILITY: removes unauthorised, expired, disabled and region-blocked sources."""
    kind = kind_for_status(match_status)
    if kind is None:
        return {"available": False, "reason": "NOT_STARTED" if match_status == "SCHEDULED" else "NO_PLAYBACK",
                "kind": None, "sources": []}
    now = utc_now()
    rows = conn.execute(
        """SELECT * FROM stream_sources WHERE match_id = ? AND content_kind = ? AND availability_status = 'ACTIVE'
           ORDER BY failure_count, CASE quality WHEN '1080p' THEN 0 WHEN '720p' THEN 1 ELSE 2 END, stream_id""",
        (match_id, kind)).fetchall()
    rows = [r for r in rows if not _expired(r, now)]
    if not rows:
        return {"available": False, "reason": "NO_AUTHORISED_STREAM", "kind": kind, "sources": []}
    allowed = [r for r in rows if region_allowed(r, country)]
    if not allowed:
        return {"available": False, "reason": "GEO_RESTRICTED", "kind": kind, "sources": []}
    return {"available": True, "reason": None, "kind": kind, "sources": [
        {"id": r["stream_id"], "provider": r["provider_name"], "type": r["stream_type"],
         "language": r["language"], "quality": r["quality"]} for r in allowed]}


# -- tokens (5.4) --------------------------------------------------------------
def _serializer(secret: str) -> URLSafeTimedSerializer:
    return URLSafeTimedSerializer(secret, salt="playback-v1")


def validate_stream_request(conn, match_id: int, stream_id: int | None, country: str | None,
                            secret: str) -> dict:
    """VALIDATE_STREAM_REQUEST: returns secure playback info or raises StreamDenied."""
    match = conn.execute("SELECT match_id, match_status FROM matches WHERE match_id = ?", (match_id,)).fetchone()
    if match is None:
        raise StreamDenied("NOT_FOUND", "Match not found", 404)
    playable = list_playable(conn, match_id, match["match_status"], country)
    if not playable["available"]:
        messages = {
            "NOT_STARTED": "The match hasn't started yet.",
            "NO_PLAYBACK": "There's nothing to play for this match.",
            "NO_AUTHORISED_STREAM": "No authorised stream is available.",
            "GEO_RESTRICTED": "This stream isn't available in your region.",
        }
        raise StreamDenied(playable["reason"], messages[playable["reason"]])
    sources = playable["sources"]
    chosen = next((s for s in sources if s["id"] == stream_id), None) if stream_id else sources[0]
    if chosen is None:
        raise StreamDenied("SOURCE_UNAVAILABLE", "That source isn't available any more.", 410)
    token = _serializer(secret).dumps({"s": chosen["id"], "m": match_id, "c": (country or "").upper()})
    return {"token": token, "url": f"/api/play/{token}", "type": chosen["type"], "stream_id": chosen["id"]}


def resolve_token(conn, token: str, secret: str, max_age: int, country: str | None) -> str:
    """Checks the token and the stream again, then returns the broadcaster URL to redirect to."""
    try:
        data = _serializer(secret).loads(token, max_age=max_age)
    except SignatureExpired:
        raise StreamDenied("EXPIRED_TOKEN", "Playback link expired; request a new one.", 410) from None
    except BadSignature:
        raise StreamDenied("INVALID_TOKEN", "Invalid playback link.", 403) from None
    row = conn.execute(
        """SELECT s.*, m.match_status FROM stream_sources s JOIN matches m ON m.match_id = s.match_id
           WHERE s.stream_id = ? AND s.match_id = ?""", (data.get("s"), data.get("m"))).fetchone()
    if row is None or row["availability_status"] != "ACTIVE" or _expired(row, utc_now()):
        raise StreamDenied("SOURCE_UNAVAILABLE", "This stream is no longer available.", 410)
    if kind_for_status(row["match_status"]) != row["content_kind"]:
        raise StreamDenied("SOURCE_UNAVAILABLE", "This stream is no longer available.", 410)
    if not region_allowed(row, country):
        raise StreamDenied("GEO_RESTRICTED", "This stream isn't available in your region.")
    return row["authorized_stream_url"]


# -- health checks (11.2 "STREAM HEALTH CHECK") ----------------------------------
class _SafeRedirect(urllib.request.HTTPRedirectHandler):
    """Follow redirects only to public hosts, so a stream URL can't be used to reach the internal network."""

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        try:
            validate_stream_url(newurl, allow_insecure=True)
        except ValueError:
            raise urllib.error.HTTPError(newurl, code, "redirect to a non-public host blocked", headers, fp)
        return super().redirect_request(req, fp, code, msg, headers, newurl)


_safe_opener = urllib.request.build_opener(_SafeRedirect)


def probe(url: str, timeout: float = 8.0, opener=None) -> tuple[bool, str | None]:
    """HEAD (falling back to a 1-byte GET) against the broadcaster. Returns (ok, error)."""
    opener = opener or _safe_opener.open
    err = "unreachable"
    for method, extra in (("HEAD", {}), ("GET", {"Range": "bytes=0-0"})):
        req = urllib.request.Request(url, method=method, headers={"User-Agent": "football-platform/0.1", **extra})
        try:
            with opener(req, timeout=timeout):
                return True, None  # urlopen raises HTTPError for 4xx/5xx
        except urllib.error.HTTPError as exc:
            err = f"HTTP {exc.code}"
            if method == "HEAD" and exc.code in (403, 405, 501):
                continue  # some CDNs refuse HEAD: retry with a tiny GET
            return False, err
        except Exception as exc:  # network, TLS, timeout
            return False, type(exc).__name__
    return False, err


def expire_streams(conn) -> int:
    cur = conn.execute("""UPDATE stream_sources SET availability_status = 'EXPIRED'
                          WHERE availability_status IN ('ACTIVE', 'UNAVAILABLE')
                            AND expires_at IS NOT NULL AND expires_at <= ?""", (utc_now(),))
    return cur.rowcount


def check_streams(conn, match_window_minutes: int = 30, prober=probe) -> dict:
    """Probe ACTIVE/UNAVAILABLE streams of live or imminent matches. DISABLED stays disabled."""
    expired = expire_streams(conn)
    soon = datetime.now(timezone.utc).timestamp() + match_window_minutes * 60
    soon_iso = datetime.fromtimestamp(soon, timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    live = ",".join(f"'{s}'" for s in LIVE_STATUSES)
    rows = conn.execute(
        f"""SELECT s.stream_id, s.authorized_stream_url, s.availability_status FROM stream_sources s
            JOIN matches m ON m.match_id = s.match_id
            WHERE s.availability_status IN ('ACTIVE', 'UNAVAILABLE')
              AND (m.match_status IN ({live}) OR (m.match_status = 'SCHEDULED' AND m.kickoff_time <= ?))""",
        (soon_iso,)).fetchall()
    changed = 0
    for r in rows:
        ok, err = prober(r["authorized_stream_url"])
        new_status = "ACTIVE" if ok else "UNAVAILABLE"
        conn.execute(
            """UPDATE stream_sources SET availability_status = ?, last_checked = ?, last_error = ?,
                   failure_count = CASE WHEN ? THEN 0 ELSE failure_count + 1 END
               WHERE stream_id = ? AND availability_status IN ('ACTIVE', 'UNAVAILABLE')""",
            (new_status, utc_now(), err, ok, r["stream_id"]))
        changed += int(new_status != r["availability_status"])
    return {"checked": len(rows), "changed": changed, "expired": expired}
