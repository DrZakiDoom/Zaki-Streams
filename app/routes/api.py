"""Public JSON API consumed by the frontend. Read-only; never exposes keys or stream URLs."""
from __future__ import annotations

import json
import queue
from datetime import datetime, timedelta, timezone

from flask import Blueprint, Response, current_app, g, jsonify, redirect, request

from ..config import LIVE_STATUSES
from ..db import connect, to_utc_string, utc_now
from ..services import highlights as highlights_mod
from ..services import hls_fetcher, queries, site, streams

bp = Blueprint("api", __name__, url_prefix="/api")


class BadRequest(Exception):
    pass


@bp.errorhandler(BadRequest)
def _bad_request(exc):
    return jsonify(error=str(exc)), 400


def ext():
    return current_app.extensions["football"]


def get_db():
    if "db" not in g:
        g.db = connect(current_app.config["APP_CONFIG"].database_path)
    return g.db


@bp.teardown_app_request
def _close_db(_exc):
    db = g.pop("db", None)
    if db is not None:
        db.close()


def meta() -> dict:
    state = ext()["sync"].state
    return {
        "api_status": state["status"],
        "last_success": state["last_success"],
        "stale": state["status"] not in ("connected", "connecting"),
    }


# -- parameter parsing ---------------------------------------------------
def parse_instant(name: str) -> datetime | None:
    value = request.args.get(name, "").strip()
    if not value:
        return None
    try:
        dt = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        raise BadRequest(f"'{name}' must be an ISO-8601 date-time") from None
    return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)


def parse_int(name: str, default=None, lo=1, hi=10**9):
    value = request.args.get(name, "").strip()
    if not value:
        return default
    if not value.isdigit():
        raise BadRequest(f"'{name}' must be a positive integer")
    return max(lo, min(hi, int(value)))


# -- endpoints -----------------------------------------------------------
@bp.get("/health")
def health():
    ok = ext()["db_ok"]
    return jsonify(status="ok" if ok else "degraded", database=ok), (200 if ok else 503)


@bp.get("/config")
def public_config():
    cfg = current_app.config["APP_CONFIG"]
    s = site.get_settings(get_db(), cfg)
    return jsonify(website_name=s["website_name"], default_theme=s["default_theme"],
                   featured_competitions=[c for c in s["featured_competitions"].split(",") if c])


@bp.get("/status")
def status():
    conn = get_db()
    placeholders = ",".join("?" * len(LIVE_STATUSES))
    live = conn.execute(f"SELECT COUNT(*) FROM matches WHERE match_status IN ({placeholders})",
                        LIVE_STATUSES).fetchone()[0]
    total = conn.execute("SELECT COUNT(*) FROM matches").fetchone()[0]
    return jsonify(**meta(), live_count=live, match_count=total, server_time=utc_now())


@bp.get("/home")
def home():
    cache = ext()["cache"]
    cached = cache.get("api:home")
    if cached is None:
        conn = get_db()
        now = utc_now()
        cfg = current_app.config["APP_CONFIG"]
        cached = {
            "live": queries.list_matches(conn, group="live", limit=20),
            "upcoming": queries.list_matches(conn, group="upcoming", start=now, limit=8),
            "recent": queries.list_matches(conn, group="results", limit=8, descending=True),
            "competitions": [c for c in queries.list_competitions(conn, site.featured(conn, cfg))
                             if c["featured"]][:10],
        }
        cache.set("api:home", cached, 10)
    return jsonify(**cached, meta=meta())


@bp.get("/matches")
def matches():
    group = request.args.get("group", "").strip().lower() or None
    if group and group not in queries.GROUPS:
        raise BadRequest(f"'group' must be one of: {', '.join(queries.GROUPS)}")
    start, end = parse_instant("from"), parse_instant("to")
    if start and end and end <= start:
        raise BadRequest("'to' must be after 'from'")
    if start and end and end - start > timedelta(days=31):
        raise BadRequest("Date range may be at most 31 days")
    team = request.args.get("team", "").strip()[:60] or None
    competition = parse_int("competition")
    limit = parse_int("limit", default=100, hi=200)
    descending = request.args.get("order", "asc") == "desc"

    if start and end:
        # FETCH_FIXTURES(date): pull from the API if this range isn't synced yet.
        date_from = start.astimezone(timezone.utc).date()
        date_to = (end - timedelta(seconds=1)).astimezone(timezone.utc).date()
        ext()["sync"].ensure_range(date_from, date_to)
        ext()["supplement"].ensure_range(date_from, date_to)

    result = queries.list_matches(
        get_db(), group=group,
        start=to_utc_string(start) if start else None,
        end=to_utc_string(end) if end else None,
        competition_id=competition, team=team, limit=limit, descending=descending)
    return jsonify(matches=result, meta=meta())


@bp.get("/matches/<int:match_id>")
def match_detail(match_id: int):
    match = queries.get_match(get_db(), match_id)
    if match is None:
        return jsonify(error="Match not found"), 404
    return jsonify(match=match, meta=meta())


@bp.get("/matches/<int:match_id>/details")
def match_details(match_id: int):
    """Events, lineups and statistics. Fetched on demand the first time if needed."""
    conn = get_db()
    row = conn.execute("SELECT match_id, match_status, kickoff_time, details_checked_at FROM matches "
                       "WHERE match_id = ?", (match_id,)).fetchone()
    if row is None:
        return jsonify(error="Match not found"), 404
    sync = ext()["sync"]
    sync.ensure_details(dict(row))
    supplement = ext()["supplement"]
    supplement.on_view(match_id)  # ESPN fills what football-data.org's plan leaves out
    ext()["highlights"].on_view(dict(row))  # official YouTube highlights for finished matches
    details = queries.get_match_details(conn, match_id)
    if details is None:
        return jsonify(error="Match not found"), 404
    return jsonify(**details, details_supported=sync.details_supported,
                   supplement_enabled=supplement.enabled,
                   highlights=highlights_mod.list_for_match(conn, match_id), meta=meta())


def visitor_country() -> str | None:
    """Country from a trusted proxy/CDN header (COUNTRY_HEADER). None if unknown."""
    header = current_app.config["APP_CONFIG"].country_header
    value = (request.headers.get(header, "") if header else "").strip().upper()
    return value if len(value) == 2 and value.isalpha() and value not in ("XX", "T1") else None


@bp.get("/matches/<int:match_id>/stream")
def stream_availability(match_id: int):
    """CHECK_STREAM_AVAILABILITY (5.1): authorised sources the visitor may watch. Never a URL."""
    conn = get_db()
    row = conn.execute("SELECT match_status FROM matches WHERE match_id = ?", (match_id,)).fetchone()
    if row is None:
        return jsonify(error="Match not found"), 404
    result = streams.list_playable(conn, match_id, row["match_status"], visitor_country())
    return jsonify(match_id=match_id, status=row["match_status"], **result)


@bp.post("/matches/<int:match_id>/stream/token")
def stream_token(match_id: int):
    """VALIDATE_STREAM_REQUEST (5.4): returns a short-lived signed playback link."""
    body = request.get_json(silent=True) or {}
    stream_id = body.get("stream_id")
    if stream_id is not None and (not isinstance(stream_id, int) or stream_id < 1):
        raise BadRequest("'stream_id' must be a positive integer")
    cfg = current_app.config["APP_CONFIG"]
    try:
        info = streams.validate_stream_request(get_db(), match_id, stream_id, visitor_country(), cfg.secret_key)
    except streams.StreamDenied as exc:
        return jsonify(error=str(exc), code=exc.code), exc.status
    return jsonify(**info, expires_in=cfg.playback_token_seconds)


@bp.get("/play/<token>")
def play(token: str):
    """Checks the token again, then sends the player to the broadcaster (URL never in page data)."""
    cfg = current_app.config["APP_CONFIG"]
    if len(token) > 500:
        return jsonify(error="Invalid playback link", code="INVALID_TOKEN"), 403
    try:
        url = streams.resolve_token(get_db(), token, cfg.secret_key, cfg.playback_token_seconds, visitor_country())
    except streams.StreamDenied as exc:
        return jsonify(error=str(exc), code=exc.code), exc.status
    resp = redirect(url, code=302)
    resp.headers["Referrer-Policy"] = "no-referrer"
    return resp


@bp.get("/announcements")
def announcements():
    now = utc_now()
    rows = get_db().execute(
        """SELECT announcement_id, title, description FROM announcements WHERE is_active = 1
           AND (start_date IS NULL OR start_date <= ?) AND (end_date IS NULL OR end_date > ?)
           ORDER BY announcement_id DESC LIMIT 3""", (now, now)).fetchall()
    return jsonify(announcements=[{"id": r[0], "title": r[1], "description": r[2]} for r in rows])


@bp.get("/competitions")
def competitions():
    cfg = current_app.config["APP_CONFIG"]
    return jsonify(competitions=queries.list_competitions(get_db(), site.featured(get_db(), cfg)), meta=meta())


@bp.get("/competitions/<int:competition_id>")
def competition_detail(competition_id: int):
    comp = queries.get_competition(get_db(), competition_id)
    if comp is None:
        return jsonify(error="Competition not found"), 404
    return jsonify(competition=comp, meta=meta())


def _competition_or_404(competition_id: int):
    row = get_db().execute("SELECT competition_id, standings_synced_at FROM competitions WHERE competition_id = ?",
                           (competition_id,)).fetchone()
    return row


@bp.get("/competitions/<int:competition_id>/standings")
def competition_standings(competition_id: int):
    row = _competition_or_404(competition_id)
    if row is None:
        return jsonify(error="Competition not found"), 404
    ext()["sync"].ensure_standings(competition_id, row["standings_synced_at"])
    conn = get_db()
    comp = queries.get_competition(conn, competition_id)
    return jsonify(competition=comp, **queries.get_standings(conn, competition_id), meta=meta())


@bp.get("/competitions/<int:competition_id>/scorers")
def competition_scorers(competition_id: int):
    row = _competition_or_404(competition_id)
    if row is None:
        return jsonify(error="Competition not found"), 404
    ext()["sync"].ensure_standings(competition_id, row["standings_synced_at"])
    conn = get_db()
    comp = queries.get_competition(conn, competition_id)
    return jsonify(competition=comp, **queries.get_scorers(conn, competition_id), meta=meta())


@bp.get("/competitions/<int:competition_id>/teams")
def competition_teams(competition_id: int):
    if _competition_or_404(competition_id) is None:
        return jsonify(error="Competition not found"), 404
    return jsonify(teams=queries.get_competition_teams(get_db(), competition_id))


@bp.get("/search")
def search():
    q = request.args.get("q", "").strip()[:60]
    if len(q) < 2:
        return jsonify(query=q, results=None, message="Type at least 2 characters to search.")
    return jsonify(query=q, results=queries.search(get_db(), q))


def _sse(event_type: str, data: dict, event_id: int | None = None) -> str:
    head = f"id: {event_id}\n" if event_id is not None else ""
    return f"{head}event: {event_type}\ndata: {json.dumps(data, separators=(',', ':'))}\n\n"


@bp.get("/live/stream")
def live_stream():
    """Server-Sent Events: pushes match changes as soon as a sync finds them.
    Browsers fall back to polling if this is unavailable (e.g. 503 when full)."""
    broker = ext()["events"]
    sub = broker.subscribe()
    if sub is None:
        return jsonify(error="Live updates are at capacity; falling back to polling"), 503
    heartbeat = current_app.config.get("SSE_HEARTBEAT_SECONDS", 20)

    def generate():
        try:
            yield "retry: 5000\n\n"
            yield _sse("hello", {"last_event": broker.last_id})
            while True:
                try:
                    event = sub.get(timeout=heartbeat)
                except queue.Empty:
                    yield ": keep-alive\n\n"  # also detects closed connections
                    continue
                if event is None:  # server shutting down
                    return
                yield _sse(event["type"], event["data"], event["id"])
        finally:
            broker.unsubscribe(sub)

    return Response(generate(), mimetype="text/event-stream", headers={
        "Cache-Control": "no-cache, no-transform",
        "X-Accel-Buffering": "no",  # disable proxy buffering (nginx)
    })


@bp.post("/matches/<int:match_id>/fetch-m3u8")
def fetch_match_m3u8(match_id: int):
    """Run headless m3u8_fetcher on a pasted or auto-discovered stream page URL."""
    row = get_db().execute(
        """SELECT m.match_id, ht.team_name AS home_name, ht.short_name AS home_short,
                  at.team_name AS away_name, at.short_name AS away_short
           FROM matches m
           LEFT JOIN teams ht ON ht.team_id = m.home_team_id
           LEFT JOIN teams at ON at.team_id = m.away_team_id
           WHERE m.match_id = ?""",
        (match_id,),
    ).fetchone()
    if row is None:
        return jsonify(error="Match not found"), 404
    body = request.get_json(silent=True) or {}
    page_url = (body.get("url") or "").strip()
    auto = bool(body.get("auto")) or not page_url
    if auto and not page_url:
        try:
            page_url = ext()["hls_finder"](
                row["home_name"] or "", row["away_name"] or "",
                row["home_short"], row["away_short"],
            ) or ""
        except Exception as exc:
            return jsonify(ok=False, auto_failed=True, error=f"Auto-search failed: {exc}"), 502
        if not page_url:
            return jsonify(
                ok=False,
                auto_failed=True,
                error="Could not automatically find a stream link for this match. Please paste a link manually.",
            ), 404
    fetcher = ext()["hls_fetcher"]
    try:
        result = fetcher(page_url)
    except ValueError as exc:
        raise BadRequest(str(exc))
    except Exception as exc:
        return jsonify(error=f"Failed to fetch stream: {exc}"), 502
    if not result.get("ok"):
        return jsonify(
            ok=False,
            auto_failed=auto,
            page_url=page_url,
            error=result.get("error") or "No .m3u8 stream found",
        ), 422
    key = ext()["hls_sessions"].put(result["info"])
    return jsonify(
        ok=True,
        proxy_url=f"/api/hls/{key}/index.m3u8",
        stream_url=result["info"]["url"],
        page_url=page_url,
        status=result.get("status", ""),
    )


@bp.get("/hls/<stream_key>/index.m3u8")
@bp.get("/hls/<stream_key>/seg")
def hls_proxy(stream_key: str):
    """Proxy an extracted HLS playlist or segment with its captured Referer/Origin/User-Agent."""
    session_info = ext()["hls_sessions"].get(stream_key)
    if session_info is None:
        return jsonify(error="HLS session expired or not found"), 404
    encoded_u = request.args.get("u") if request.path.endswith("/seg") else None
    if request.path.endswith("/seg") and not encoded_u:
        raise BadRequest("Missing segment parameter")
    try:
        data, ctype, status = hls_fetcher.fetch_proxied(session_info, stream_key, encoded_u)
    except ValueError as exc:
        raise BadRequest(str(exc))
    except Exception as exc:
        return jsonify(error=f"Upstream stream error: {exc}"), 502
    return Response(data, status=status, mimetype=ctype, headers={"Cache-Control": "no-store"})


@bp.route("/<path:_unknown>", methods=["GET", "POST", "PUT", "PATCH", "DELETE"])
def api_not_found(_unknown):
    return jsonify(error="Not found"), 404
