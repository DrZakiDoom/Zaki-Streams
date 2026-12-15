"""Admin API (blueprint Part 10). Every route needs a signed-in, active account;
every change needs the CSRF header and is written to admin_audit_log."""
from __future__ import annotations

import json
import logging
import re
import threading
from datetime import datetime, timezone
from functools import wraps

from flask import Blueprint, current_app, g, jsonify, request, session

from .. import security
from ..config import LIVE_STATUSES
from ..db import utc_now
from ..services import highlights as highlights_mod
from ..services import queries, site, streams
from .api import BadRequest, ext, get_db

bp = Blueprint("admin", __name__, url_prefix="/api/admin")
log = logging.getLogger(__name__)

USERNAME_RE = re.compile(r"^[A-Za-z0-9_.-]{3,40}$")
EMAIL_RE = re.compile(r"^[^@\s]{1,64}@[^@\s]{1,190}\.[A-Za-z]{2,}$")


@bp.errorhandler(BadRequest)
def _bad_request(exc):
    return jsonify(error=str(exc)), 400


def cfg():
    return current_app.config["APP_CONFIG"]


def guard() -> security.LoginGuard:
    return ext()["login_guard"]


# -- auth ------------------------------------------------------------------------
def current_user():
    if "admin_user" in g:
        return g.admin_user
    user = None
    uid = session.get("uid")
    if uid:
        row = get_db().execute("SELECT user_id, username, email, role, account_status, updated_at FROM users "
                               "WHERE user_id = ?", (uid,)).fetchone()
        # a password change or disable (updated_at moves) ends every existing session
        if row and row["account_status"] == "active" and row["updated_at"] == session.get("stamp"):
            user = dict(row)
        else:
            session.clear()
    g.admin_user = user
    return user


def requires(role: str = "editor"):
    def deco(fn):
        @wraps(fn)
        def wrapper(*args, **kwargs):
            user = current_user()
            if user is None:
                return jsonify(error="Sign in required"), 401
            if request.method not in ("GET", "HEAD") and not security.csrf_ok():
                return jsonify(error="Security token missing or invalid. Reload the page."), 403
            if role == "admin" and user["role"] != "admin":
                return jsonify(error="Only administrators can do this"), 403
            return fn(*args, **kwargs)
        return wrapper
    return deco


def log_action(action: str, target: str | None = None, details=None) -> None:
    user = current_user()
    text = json.dumps(details, sort_keys=True) if isinstance(details, (dict, list)) else details
    security.audit(get_db(), user and user["user_id"], action, target, text)


def body() -> dict:
    data = request.get_json(silent=True)
    if not isinstance(data, dict):
        raise BadRequest("Expected a JSON object")
    return data


@bp.after_request
def _csrf_cookie(resp):
    """Copy the session's CSRF token into a cookie the page can read (it can't read the session)."""
    if session.get("csrf"):
        resp.set_cookie(security.CSRF_COOKIE, session["csrf"], samesite="Strict", secure=cfg().cookie_secure,
                        httponly=False, max_age=cfg().session_hours * 3600)
    return resp


@bp.get("/me")
def me():
    user = current_user()
    security.csrf_token()
    if user is None:
        return jsonify(user=None)
    return jsonify(user={k: user[k] for k in ("user_id", "username", "email", "role")})


@bp.post("/login")
def login():
    if not security.csrf_ok():
        return jsonify(error="Security token missing or invalid. Reload the page."), 403
    data = body()
    username = str(data.get("username", "")).strip()[:100]
    password = str(data.get("password", ""))[:300]
    ip = security.client_ip()
    keys = (f"ip:{ip}", f"user:{username.lower()}")
    wait = guard().locked_for(*keys)
    if wait > 0:
        return jsonify(error=f"Too many failed attempts. Try again in {int(wait // 60) + 1} min."), 429
    conn = get_db()
    row = conn.execute("SELECT user_id, password_hash, account_status, updated_at FROM users "
                       "WHERE username = ? COLLATE NOCASE OR email = ? COLLATE NOCASE", (username, username)).fetchone()
    ok = security.verify_password(row["password_hash"] if row else None, password)
    if not ok or row["account_status"] != "active":
        guard().failure(*keys)
        security.audit(conn, row["user_id"] if row else None, "login_failed", username or None)
        conn.commit()
        return jsonify(error="Wrong username or password"), 401
    guard().success(*keys)
    session.clear()
    session.permanent = True
    session["uid"] = row["user_id"]
    session["stamp"] = row["updated_at"]
    security.csrf_token()  # fresh token for the new session
    g.pop("admin_user", None)
    log_action("login")
    conn.commit()
    return me()


@bp.post("/logout")
@requires()
def logout():
    log_action("logout")
    get_db().commit()
    session.clear()
    security.csrf_token()
    return jsonify(ok=True)


# -- dashboard (10.2) ----------------------------------------------------------------
@bp.get("/dashboard")
@requires()
def dashboard():
    conn = get_db()
    placeholders = ",".join("?" * len(LIVE_STATUSES))
    one = lambda sql, *a: conn.execute(sql, a).fetchone()[0]  # noqa: E731
    today = datetime.now(timezone.utc).strftime("%Y-%m-%d")
    counts = {
        "matches": one("SELECT COUNT(*) FROM matches"),
        "today": one("SELECT COUNT(*) FROM matches WHERE substr(kickoff_time, 1, 10) = ?", today),
        "live": conn.execute(f"SELECT COUNT(*) FROM matches WHERE match_status IN ({placeholders})",
                             LIVE_STATUSES).fetchone()[0],
        "competitions": one("SELECT COUNT(*) FROM competitions"),
        "teams": one("SELECT COUNT(*) FROM teams"),
        "streams_active": one("SELECT COUNT(*) FROM stream_sources WHERE availability_status = 'ACTIVE'"),
        "streams_problem": one("SELECT COUNT(*) FROM stream_sources WHERE availability_status = 'UNAVAILABLE'"),
        "sync_errors_24h": one("SELECT COUNT(*) FROM api_sync_logs WHERE status = 'error' "
                               "AND created_at >= strftime('%Y-%m-%dT%H:%M:%SZ', 'now', '-1 day')"),
    }
    logs = conn.execute("SELECT service_name, operation, status, error_message, execution_time, created_at "
                        "FROM api_sync_logs ORDER BY log_id DESC LIMIT 25").fetchall()
    sync = ext()["sync"]
    client = sync.client
    return jsonify(
        counts=counts,
        api={**sync.state, "configured": client.configured, "details_supported": sync.details_supported,
             "requests_last_minute": client.requests_in_window() if hasattr(client, "requests_in_window") else None,
             "rate_limit_per_minute": cfg().rate_limit_per_minute},
        details_source=ext()["supplement"].status(),
        highlights=ext()["highlights"].status(),
        scheduler={"enabled": cfg().enable_scheduler, "running": bool(ext().get("scheduler_running"))},
        live_clients=ext()["events"].subscriber_count,
        sync_logs=[dict(r) for r in logs],
        backups=site.list_backups(cfg().database_path)[:5],
        server_time=utc_now(),
    )


SYNC_JOBS = {
    "today": lambda s: s.sync_today(),
    "fixtures": lambda s: s.sync_fixture_window(),
    "details": lambda s: s.sync_details_batch(),
    "standings": lambda s: s.sync_standings_batch(),
}
_sync_lock = threading.Lock()


@bp.post("/sync")
@requires()
def run_sync():
    job = body().get("job")
    if job not in SYNC_JOBS:
        raise BadRequest(f"'job' must be one of {', '.join(SYNC_JOBS)}")
    sync = ext()["sync"]
    if not sync.client.configured:
        return jsonify(error="The football-data.org API key isn't configured"), 409
    if not _sync_lock.acquire(blocking=False):
        return jsonify(error="A manual sync is already running"), 409

    def work():
        try:
            SYNC_JOBS[job](sync)
        except Exception:
            log.exception("Manual sync %s failed", job)
        finally:
            _sync_lock.release()

    threading.Thread(target=work, name=f"manual-sync-{job}", daemon=True).start()
    log_action("sync", job)
    get_db().commit()
    return jsonify(started=job), 202


# -- matches lookup (for attaching streams) -----------------------------------------
@bp.get("/matches")
@requires()
def find_matches():
    q = request.args.get("q", "").strip()[:60]
    day = request.args.get("date", "").strip()
    sql = queries.MATCH_SELECT + " WHERE 1=1"
    args: dict = {"now": utc_now()}
    if q:
        args["like"] = queries.like_pattern(q)
        sql += (" AND (hm.team_name LIKE :like ESCAPE '\\' OR aw.team_name LIKE :like ESCAPE '\\'"
                " OR c.competition_name LIKE :like ESCAPE '\\')")
    if day:
        if not re.fullmatch(r"\d{4}-\d{2}-\d{2}", day):
            raise BadRequest("'date' must be YYYY-MM-DD")
        sql += " AND substr(m.kickoff_time, 1, 10) = :day"
        args["day"] = day
    elif not q:
        sql += " AND m.kickoff_time >= strftime('%Y-%m-%dT%H:%M:%SZ', 'now', '-1 day')"
    sql += " ORDER BY m.kickoff_time LIMIT 50"
    rows = get_db().execute(sql, args).fetchall()
    return jsonify(matches=[queries.serialize_match(r) for r in rows])


# -- streams (10.3) ---------------------------------------------------------------------
def serialize_stream(r) -> dict:
    return {
        "id": r["stream_id"], "match_id": r["match_id"], "provider": r["provider_name"],
        "url": r["authorized_stream_url"], "authorization_reference": r["authorization_reference"],
        "type": r["stream_type"], "kind": r["content_kind"], "language": r["language"], "quality": r["quality"],
        "status": r["availability_status"], "regions": streams._regions(r["region_restrictions"]),
        "expires_at": r["expires_at"], "last_checked": r["last_checked"], "last_error": r["last_error"],
        "failure_count": r["failure_count"], "created_at": r["created_at"],
    }


def _parse_time(value):
    if value in (None, ""):
        return None
    try:
        dt = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except ValueError:
        raise BadRequest("'expires_at' must be an ISO-8601 date-time") from None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def stream_fields(data: dict, partial: bool) -> dict:
    out = {}

    def text(key, column, required, max_len, upper=False):
        if key not in data:
            if required and not partial:
                raise BadRequest(f"'{key}' is required")
            return
        value = data[key]
        if value is None or (isinstance(value, str) and not value.strip()):
            if required:
                raise BadRequest(f"'{key}' is required")
            out[column] = None
            return
        if not isinstance(value, str) or len(value.strip()) > max_len:
            raise BadRequest(f"'{key}' must be text up to {max_len} characters")
        out[column] = value.strip().upper() if upper else value.strip()

    text("provider", "provider_name", True, 80)
    text("authorization_reference", "authorization_reference", True, 120)
    text("language", "language", False, 40)
    text("quality", "quality", False, 20)
    if "url" in data or not partial:
        try:
            out["authorized_stream_url"] = streams.validate_stream_url(
                data.get("url"), allow_insecure=cfg().allow_insecure_streams,
                resolve=current_app.config.get("RESOLVE_STREAM_HOSTS", True))
        except ValueError as exc:
            raise BadRequest(str(exc)) from None
    for key, column, allowed, default in (("type", "stream_type", streams.STREAM_TYPES, None),
                                          ("kind", "content_kind", streams.CONTENT_KINDS, "LIVE"),
                                          ("status", "availability_status", ("ACTIVE", "DISABLED"), "DISABLED")):
        if key in data:
            value = str(data[key]).upper()
            if value not in allowed:
                raise BadRequest(f"'{key}' must be one of {', '.join(allowed)}")
            out[column] = value
        elif not partial:
            if default is None:
                raise BadRequest(f"'{key}' is required")
            out[column] = default
    if "regions" in data:
        regions = data["regions"]
        if regions in (None, "", []):
            out["region_restrictions"] = None
        else:
            if isinstance(regions, str):
                regions = [r for r in re.split(r"[,\s]+", regions) if r]
            if not isinstance(regions, list) or not all(isinstance(r, str) and re.fullmatch(r"[A-Za-z]{2}", r)
                                                        for r in regions):
                raise BadRequest("'regions' must be 2-letter country codes, e.g. GB, IE")
            out["region_restrictions"] = json.dumps(sorted({r.upper() for r in regions}))
    if "expires_at" in data:
        out["expires_at"] = _parse_time(data["expires_at"])
    return out


def _stream_or_404(stream_id: int):
    row = get_db().execute("SELECT * FROM stream_sources WHERE stream_id = ?", (stream_id,)).fetchone()
    if row is None:
        raise _NotFound()
    return row


class _NotFound(Exception):
    pass


@bp.errorhandler(_NotFound)
def _not_found(_exc):
    return jsonify(error="Not found"), 404


def _streams_changed() -> None:
    ext()["cache"].invalidate_prefix("api:")
    ext()["cache"].invalidate_prefix("csp:")


@bp.get("/streams")
@requires()
def list_streams():
    args, where = [], ""
    if request.args.get("match_id", "").isdigit():
        where, args = " WHERE s.match_id = ?", [int(request.args["match_id"])]
    rows = get_db().execute(
        f"""SELECT s.*, ht.team_name AS home_name, at.team_name AS away_name, m.kickoff_time, m.match_status
            FROM stream_sources s JOIN matches m ON m.match_id = s.match_id
            LEFT JOIN teams ht ON ht.team_id = m.home_team_id LEFT JOIN teams at ON at.team_id = m.away_team_id
            {where} ORDER BY m.kickoff_time DESC, s.stream_id LIMIT 200""", args).fetchall()
    return jsonify(streams=[{**serialize_stream(r), "match": {
        "home": r["home_name"], "away": r["away_name"], "kickoff": r["kickoff_time"], "status": r["match_status"]}}
        for r in rows])


@bp.post("/streams")
@requires()
def create_stream():
    data = body()
    match_id = data.get("match_id")
    conn = get_db()
    if not isinstance(match_id, int) or conn.execute("SELECT 1 FROM matches WHERE match_id = ?",
                                                     (match_id,)).fetchone() is None:
        raise BadRequest("'match_id' must be an existing match")
    if data.get("confirm_authorised") is not True:
        raise BadRequest("Confirm that the broadcaster has authorised this stream for this platform")
    fields = stream_fields(data, partial=False)
    fields["match_id"] = match_id
    cols = ", ".join(fields)
    cur = conn.execute(f"INSERT INTO stream_sources ({cols}) VALUES ({', '.join('?' * len(fields))})",
                       list(fields.values()))
    log_action("stream_create", f"stream:{cur.lastrowid}",
               {"match_id": match_id, "provider": fields["provider_name"],
                "authorization_reference": fields["authorization_reference"]})
    conn.commit()
    _streams_changed()
    return jsonify(stream=serialize_stream(_stream_or_404(cur.lastrowid))), 201


@bp.put("/streams/<int:stream_id>")
@requires()
def update_stream(stream_id: int):
    _stream_or_404(stream_id)
    fields = stream_fields(body(), partial=True)
    if not fields:
        raise BadRequest("Nothing to update")
    if "availability_status" in fields and fields["availability_status"] == "ACTIVE":
        fields["failure_count"] = 0
        fields["last_error"] = None
    conn = get_db()
    conn.execute(f"UPDATE stream_sources SET {', '.join(f'{k} = ?' for k in fields)} WHERE stream_id = ?",
                 [*fields.values(), stream_id])
    log_action("stream_update", f"stream:{stream_id}",
               {k: v for k, v in fields.items() if k != "authorized_stream_url"} | (
                   {"url_changed": True} if "authorized_stream_url" in fields else {}))
    conn.commit()
    _streams_changed()
    return jsonify(stream=serialize_stream(_stream_or_404(stream_id)))


@bp.post("/streams/<int:stream_id>/check")
@requires()
def check_stream(stream_id: int):
    row = _stream_or_404(stream_id)
    ok, err = ext()["prober"](row["authorized_stream_url"])
    conn = get_db()
    conn.execute("UPDATE stream_sources SET last_checked = ?, last_error = ? WHERE stream_id = ?",
                 (utc_now(), err, stream_id))
    log_action("stream_check", f"stream:{stream_id}", {"ok": ok, "error": err})
    conn.commit()
    return jsonify(ok=ok, error=err, stream=serialize_stream(_stream_or_404(stream_id)))


@bp.delete("/streams/<int:stream_id>")
@requires("admin")
def delete_stream(stream_id: int):
    row = _stream_or_404(stream_id)
    conn = get_db()
    conn.execute("DELETE FROM stream_sources WHERE stream_id = ?", (stream_id,))
    log_action("stream_delete", f"stream:{stream_id}", {"match_id": row["match_id"], "provider": row["provider_name"]})
    conn.commit()
    _streams_changed()
    return jsonify(ok=True)


# -- highlights (YouTube) -------------------------------------------------------------------
@bp.get("/highlights")
@requires()
def list_highlights():
    args, where = [], ""
    if request.args.get("match_id", "").isdigit():
        where, args = " WHERE x.match_id = ?", [int(request.args["match_id"])]
    rows = get_db().execute(
        f"""SELECT x.*, ht.team_name AS home_name, at.team_name AS away_name, m.kickoff_time
            FROM match_highlights x JOIN matches m ON m.match_id = x.match_id
            LEFT JOIN teams ht ON ht.team_id = m.home_team_id LEFT JOIN teams at ON at.team_id = m.away_team_id
            {where} ORDER BY m.kickoff_time DESC, x.highlight_id LIMIT 200""", args).fetchall()
    return jsonify(highlights=[{
        "id": r["highlight_id"], "match_id": r["match_id"], "video_id": r["video_id"], "title": r["title"],
        "channel": r["channel_name"], "source": r["source"], "hidden": bool(r["hidden"]),
        "url": f"https://www.youtube.com/watch?v={r['video_id']}",
        "match": {"home": r["home_name"], "away": r["away_name"], "kickoff": r["kickoff_time"]}} for r in rows],
        status=ext()["highlights"].status())


@bp.post("/highlights")
@requires()
def add_highlight():
    data = body()
    match_id = data.get("match_id")
    conn = get_db()
    if not isinstance(match_id, int) or conn.execute("SELECT 1 FROM matches WHERE match_id = ?",
                                                     (match_id,)).fetchone() is None:
        raise BadRequest("'match_id' must be an existing match")
    video_id = highlights_mod.youtube_id(str(data.get("url") or ""))
    if not video_id:
        raise BadRequest("Paste a YouTube video link (youtube.com/watch?v=… or youtu.be/…)")
    title = str(data.get("title") or "").strip()[:300] or "Match highlights"
    channel = str(data.get("channel") or "").strip()[:80] or None
    conn.execute(
        """INSERT INTO match_highlights (match_id, video_id, title, channel_name, published_at, source, hidden)
           VALUES (?, ?, ?, ?, ?, 'admin', 0)
           ON CONFLICT (match_id, video_id) DO UPDATE SET hidden = 0, source = 'admin', title = excluded.title,
               channel_name = COALESCE(excluded.channel_name, channel_name)""",
        (match_id, video_id, title, channel, utc_now()))
    log_action("highlight_add", f"match:{match_id}", {"video_id": video_id})
    conn.commit()
    ext()["cache"].invalidate_prefix("api:")
    return jsonify(ok=True, video_id=video_id), 201


@bp.put("/highlights/<int:hid>")
@requires()
def set_highlight_hidden(hid: int):
    hidden = body().get("hidden")
    if not isinstance(hidden, bool):
        raise BadRequest("'hidden' must be true or false")
    conn = get_db()
    if conn.execute("UPDATE match_highlights SET hidden = ? WHERE highlight_id = ?", (int(hidden), hid)).rowcount == 0:
        raise _NotFound()
    log_action("highlight_hide" if hidden else "highlight_show", f"highlight:{hid}")
    conn.commit()
    ext()["cache"].invalidate_prefix("api:")
    return jsonify(ok=True)


@bp.post("/highlights/find")
@requires()
def find_highlights_now():
    service = ext()["highlights"]
    if not service.enabled:
        return jsonify(error="YouTube highlights are turned off (YOUTUBE_HIGHLIGHTS=off)"), 409
    found = service.find()
    log_action("highlight_search", None, {"found": found})
    get_db().commit()
    return jsonify(found=found, status=service.status())


# -- competitions ----------------------------------------------------------------------
@bp.get("/competitions")
@requires()
def admin_competitions():
    rows = get_db().execute(
        """SELECT c.competition_id, c.competition_name, c.competition_code, c.country, c.is_active,
                  c.standings_synced_at, c.standings_available, c.scorers_available,
                  (SELECT COUNT(*) FROM matches m WHERE m.competition_id = c.competition_id) AS match_count
           FROM competitions c ORDER BY c.competition_name""").fetchall()
    return jsonify(competitions=[dict(r) for r in rows])


@bp.put("/competitions/<int:competition_id>")
@requires()
def update_competition(competition_id: int):
    data = body()
    if not isinstance(data.get("is_active"), bool):
        raise BadRequest("'is_active' must be true or false")
    conn = get_db()
    cur = conn.execute("UPDATE competitions SET is_active = ? WHERE competition_id = ?",
                       (int(data["is_active"]), competition_id))
    if cur.rowcount == 0:
        raise _NotFound()
    log_action("competition_update", f"competition:{competition_id}", {"is_active": data["is_active"]})
    conn.commit()
    ext()["cache"].invalidate_prefix("api:")
    return jsonify(ok=True)


# -- announcements -------------------------------------------------------------------
def announcement_fields(data: dict) -> dict:
    title = data.get("title")
    if not isinstance(title, str) or not 1 <= len(title.strip()) <= 120:
        raise BadRequest("'title' must be 1-120 characters")
    desc = data.get("description") or None
    if desc is not None and (not isinstance(desc, str) or len(desc) > 500):
        raise BadRequest("'description' must be up to 500 characters")
    return {"title": title.strip(), "description": desc and desc.strip(),
            "is_active": 1 if data.get("is_active", True) else 0,
            "start_date": _parse_time(data.get("start_date")), "end_date": _parse_time(data.get("end_date"))}


@bp.get("/announcements")
@requires()
def list_announcements():
    rows = get_db().execute("SELECT * FROM announcements ORDER BY announcement_id DESC").fetchall()
    return jsonify(announcements=[dict(r) for r in rows])


@bp.post("/announcements")
@requires()
def create_announcement():
    f = announcement_fields(body())
    conn = get_db()
    cur = conn.execute("INSERT INTO announcements (title, description, is_active, start_date, end_date) "
                       "VALUES (?, ?, ?, ?, ?)", tuple(f.values()))
    log_action("announcement_create", f"announcement:{cur.lastrowid}", {"title": f["title"]})
    conn.commit()
    return jsonify(id=cur.lastrowid), 201


@bp.put("/announcements/<int:aid>")
@requires()
def update_announcement(aid: int):
    f = announcement_fields(body())
    conn = get_db()
    cur = conn.execute("UPDATE announcements SET title = ?, description = ?, is_active = ?, start_date = ?, "
                       "end_date = ? WHERE announcement_id = ?", (*f.values(), aid))
    if cur.rowcount == 0:
        raise _NotFound()
    log_action("announcement_update", f"announcement:{aid}", {"is_active": f["is_active"]})
    conn.commit()
    return jsonify(ok=True)


@bp.delete("/announcements/<int:aid>")
@requires()
def delete_announcement(aid: int):
    conn = get_db()
    if conn.execute("DELETE FROM announcements WHERE announcement_id = ?", (aid,)).rowcount == 0:
        raise _NotFound()
    log_action("announcement_delete", f"announcement:{aid}")
    conn.commit()
    return jsonify(ok=True)


# -- settings (10.5) -------------------------------------------------------------------
@bp.get("/settings")
@requires()
def get_settings():
    return jsonify(settings=site.get_settings(get_db(), cfg()), themes=list(site.THEMES))


@bp.put("/settings")
@requires("admin")
def put_settings():
    data = body()
    try:
        saved = site.save_settings(get_db(), data)
    except ValueError as exc:
        raise BadRequest(str(exc)) from None
    log_action("settings_update", None, saved)
    get_db().commit()
    ext()["cache"].invalidate_prefix("api:")
    return jsonify(settings=site.get_settings(get_db(), cfg()))


# -- users -------------------------------------------------------------------------------
@bp.get("/users")
@requires("admin")
def list_users():
    rows = get_db().execute("SELECT user_id, username, email, role, account_status, created_at FROM users "
                            "ORDER BY username").fetchall()
    return jsonify(users=[dict(r) for r in rows])


@bp.post("/users")
@requires("admin")
def create_user():
    data = body()
    username, email = str(data.get("username", "")).strip(), str(data.get("email", "")).strip()
    role = data.get("role", "editor")
    if not USERNAME_RE.fullmatch(username):
        raise BadRequest("Username: 3-40 letters, numbers, dot, dash or underscore")
    if not EMAIL_RE.fullmatch(email):
        raise BadRequest("Enter a valid email address")
    if role not in ("admin", "editor"):
        raise BadRequest("'role' must be admin or editor")
    problem = security.password_problem(data.get("password"))
    if problem:
        raise BadRequest(problem)
    conn = get_db()
    try:
        cur = conn.execute("INSERT INTO users (username, email, password_hash, role) VALUES (?, ?, ?, ?)",
                           (username, email, security.hash_password(data["password"]), role))
    except Exception:
        raise BadRequest("That username or email is already used") from None
    log_action("user_create", f"user:{cur.lastrowid}", {"username": username, "role": role})
    conn.commit()
    return jsonify(id=cur.lastrowid), 201


@bp.put("/users/<int:user_id>")
@requires("admin")
def update_user(user_id: int):
    data = body()
    conn = get_db()
    target = conn.execute("SELECT * FROM users WHERE user_id = ?", (user_id,)).fetchone()
    if target is None:
        raise _NotFound()
    fields = {}
    if "role" in data:
        if data["role"] not in ("admin", "editor"):
            raise BadRequest("'role' must be admin or editor")
        fields["role"] = data["role"]
    if "account_status" in data:
        if data["account_status"] not in ("active", "disabled"):
            raise BadRequest("'account_status' must be active or disabled")
        fields["account_status"] = data["account_status"]
    if "password" in data:
        problem = security.password_problem(data["password"])
        if problem:
            raise BadRequest(problem)
        fields["password_hash"] = security.hash_password(data["password"])
    if not fields:
        raise BadRequest("Nothing to update")
    me_ = current_user()
    demoting_self = user_id == me_["user_id"] and (fields.get("role") == "editor"
                                                    or fields.get("account_status") == "disabled")
    if demoting_self:
        raise BadRequest("You can't remove your own administrator access")
    fields["updated_at"] = utc_now() + f"#{security.secrets.token_hex(4)}"  # ends that user's sessions
    conn.execute(f"UPDATE users SET {', '.join(f'{k} = ?' for k in fields)} WHERE user_id = ?",
                 [*fields.values(), user_id])
    log_action("user_update", f"user:{user_id}",
               {k: v for k, v in fields.items() if k not in ("password_hash", "updated_at")}
               | ({"password_changed": True} if "password_hash" in fields else {}))
    conn.commit()
    if user_id == me_["user_id"]:
        session["stamp"] = fields["updated_at"]  # keep the current session after changing own password
    return jsonify(ok=True)


# -- audit + backups ----------------------------------------------------------------------
@bp.get("/audit")
@requires("admin")
def audit_log():
    rows = get_db().execute(
        """SELECT a.audit_id, a.action, a.target, a.details, a.ip, a.created_at, u.username
           FROM admin_audit_log a LEFT JOIN users u ON u.user_id = a.user_id
           ORDER BY a.audit_id DESC LIMIT 200""").fetchall()
    return jsonify(entries=[dict(r) for r in rows])


@bp.post("/backup")
@requires("admin")
def backup_now():
    path = site.create_backup(cfg().database_path, cfg().backup_keep or 7)
    log_action("backup", path.name)
    get_db().commit()
    return jsonify(backup=path.name, backups=site.list_backups(cfg().database_path)), 201
