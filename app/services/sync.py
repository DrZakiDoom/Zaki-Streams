"""Turns football-data.org responses into database rows (blueprint 6.2, 6.3, 11.3).

Nothing here invents data: a match the API did not send is never created, and
fields the API leaves empty stay NULL.
"""
from __future__ import annotations

import logging
import sqlite3
import threading
import time
from datetime import date, datetime, timedelta, timezone

from ..config import LIVE_STATUSES, Config
from ..db import connect, to_utc_string, utc_now
from . import details as details_mod
from .football_api import (AUTH, CLIENT, NETWORK, NOT_CONFIGURED, RATE_LIMIT, SERVER, TIMEOUT, ApiError,
                           FootballDataClient)

log = logging.getLogger(__name__)
SERVICE = "football-data.org"

STATUS_MAP = {
    "SCHEDULED": "SCHEDULED",
    "TIMED": "SCHEDULED",
    "IN_PLAY": "LIVE",
    "LIVE": "LIVE",
    "PAUSED": "HALFTIME",          # football-data uses PAUSED for half-time and other breaks
    "EXTRA_TIME": "EXTRA_TIME",
    "PENALTY_SHOOTOUT": "PENALTIES",
    "FINISHED": "COMPLETED",
    "AWARDED": "COMPLETED",
    "POSTPONED": "POSTPONED",
    "CANCELLED": "CANCELLED",
    "SUSPENDED": "SUSPENDED",
}


def map_status(raw: str | None) -> str | None:
    return STATUS_MAP.get((raw or "").upper())


def _pair(d) -> tuple:
    d = d if isinstance(d, dict) else {}
    return d.get("home"), d.get("away")


def compute_score(score: dict | None) -> tuple:
    """Return (home, away, ht_home, ht_away, pen_home, pen_away).

    For shoot-outs football-data.org folds penalty goals into fullTime, so the
    match score is rebuilt from regularTime + extraTime when available.
    """
    score = score if isinstance(score, dict) else {}
    ft = _pair(score.get("fullTime"))
    ht = _pair(score.get("halfTime"))
    pens = (None, None)
    if score.get("duration") == "PENALTY_SHOOTOUT":
        pens = _pair(score.get("penalties"))
        rt, et = _pair(score.get("regularTime")), _pair(score.get("extraTime"))
        if None not in rt:
            ft = (rt[0] + (et[0] or 0), rt[1] + (et[1] or 0))
        elif None not in pens and None not in ft:
            ft = (ft[0] - pens[0], ft[1] - pens[1])
    return (*ft, *ht, *pens)


def parse_utc(value: str) -> datetime:
    dt = datetime.fromisoformat(value.replace("Z", "+00:00"))
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt


def validate_match(m) -> bool:
    if not isinstance(m, dict) or not isinstance(m.get("id"), int):
        return False
    comp = m.get("competition")
    if not isinstance(comp, dict) or not isinstance(comp.get("id"), int) or not comp.get("name"):
        return False
    if map_status(m.get("status")) is None:
        return False
    if not isinstance(m.get("homeTeam"), dict) or not isinstance(m.get("awayTeam"), dict):
        return False
    try:
        parse_utc(str(m.get("utcDate")))
    except ValueError:
        return False
    return True


def _season_label(season) -> str | None:
    if not isinstance(season, dict):
        return None
    start, end = str(season.get("startDate") or ""), str(season.get("endDate") or "")
    if len(start) >= 4 and len(end) >= 4:
        return start[:4] if start[:4] == end[:4] else f"{start[:4]}/{end[2:4]}"
    return None


def upsert_competition(conn, comp: dict, area: dict | None, season, now: str) -> int:
    row = conn.execute(
        """INSERT INTO competitions (external_competition_id, competition_code, competition_name, competition_logo,
                                     country, season, competition_type, is_active, last_updated)
           VALUES (?, ?, ?, ?, ?, ?, ?, 1, ?)
           ON CONFLICT (external_competition_id) DO UPDATE SET
               competition_code = excluded.competition_code,
               competition_name = excluded.competition_name,
               competition_logo = COALESCE(excluded.competition_logo, competitions.competition_logo),
               country = COALESCE(excluded.country, competitions.country),
               season = COALESCE(excluded.season, competitions.season),
               competition_type = COALESCE(excluded.competition_type, competitions.competition_type),
               last_updated = excluded.last_updated
           RETURNING competition_id""",
        (comp["id"], comp.get("code"), comp["name"], comp.get("emblem"),
         (area or {}).get("name") if isinstance(area, dict) else None,
         _season_label(season), comp.get("type"), now),
    ).fetchone()
    return row[0]


# Competitions listed even before any of their matches fall inside the sync window
# (the Champions League has weeks without matches). football-data.org ids.
SEED_COMPETITIONS = (
    ({"id": 2001, "code": "CL", "name": "UEFA Champions League",
      "emblem": "https://crests.football-data.org/CL.png", "type": "CUP"}, {"name": "Europe"}),
)


def seed_competitions(conn, now: str) -> None:
    """Make sure the always-listed competitions exist (ESPN-only ones included)."""
    from .espn import ESPN_SCHEDULE_LEAGUES
    seeds = list(SEED_COMPETITIONS) + [
        ({"id": m["id"], "code": code, "name": m["name"], "emblem": m["logo"], "type": m["type"]},
         {"name": m["country"]}) for code, m in ESPN_SCHEDULE_LEAGUES.items()]
    for comp, area in seeds:
        if not conn.execute("SELECT 1 FROM competitions WHERE external_competition_id = ?", (comp["id"],)).fetchone():
            upsert_competition(conn, comp, area, None, now)
    conn.commit()


def upsert_team(conn, team: dict, now: str) -> int | None:
    # Knock-out fixtures can have undecided teams (id/name null): keep them NULL.
    if not isinstance(team.get("id"), int) or not team.get("name"):
        return None
    row = conn.execute(
        """INSERT INTO teams (external_team_id, team_name, short_name, tla, team_logo, last_updated)
           VALUES (?, ?, ?, ?, ?, ?)
           ON CONFLICT (external_team_id) DO UPDATE SET
               team_name = excluded.team_name,
               short_name = COALESCE(excluded.short_name, teams.short_name),
               tla = COALESCE(excluded.tla, teams.tla),
               team_logo = COALESCE(excluded.team_logo, teams.team_logo),
               last_updated = excluded.last_updated
           RETURNING team_id""",
        (team["id"], team["name"], team.get("shortName"), team.get("tla"), team.get("crest"), now),
    ).fetchone()
    return row[0]


PRE_MATCH = {"SCHEDULED"}


def is_stale(before, status: str, api_updated: str | None) -> bool:
    """football-data.org sometimes answers a date range with an old cached copy (e.g. a finished
    match still TIMED with no score). Never let older data overwrite newer data:
      * older lastUpdated than what we stored -> ignore;
      * a finished match going back to not-started -> ignore unless the API's copy is newer."""
    stored = before["api_updated_at"]
    if api_updated and stored and api_updated < stored:
        return True
    if before["match_status"] == "COMPLETED" and status in PRE_MATCH:
        return not (api_updated and stored and api_updated > stored)
    return False


def upsert_match(conn, m: dict, now: str) -> tuple[int, bool]:
    comp_id = upsert_competition(conn, m["competition"], m.get("area"), m.get("season"), now)
    home_id = upsert_team(conn, m["homeTeam"], now)
    away_id = upsert_team(conn, m["awayTeam"], now)
    status = map_status(m["status"])
    home, away, ht_home, ht_away, pen_home, pen_away = compute_score(m.get("score"))
    referee = next((r.get("name") for r in m.get("referees") or []
                    if isinstance(r, dict) and r.get("type") == "REFEREE"), None)
    minute = m.get("minute") if isinstance(m.get("minute"), int) else None
    kickoff = to_utc_string(parse_utc(m["utcDate"]))

    try:
        api_updated = to_utc_string(parse_utc(m["lastUpdated"])) if m.get("lastUpdated") else None
    except (TypeError, ValueError):
        api_updated = None

    before = conn.execute(
        """SELECT match_id, match_status, home_score, away_score, match_minute, api_updated_at
           FROM matches WHERE external_match_id = ?""",
        (m["id"],),
    ).fetchone()
    if before is not None and is_stale(before, status, api_updated):
        return before["match_id"], None
    row = conn.execute(
        """INSERT INTO matches (external_match_id, competition_id, home_team_id, away_team_id, kickoff_time,
                                match_status, raw_status, match_minute, matchday, stage,
                                home_score, away_score, home_halftime_score, away_halftime_score,
                                home_penalties, away_penalties, venue, referee, last_updated, api_updated_at)
           VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
           ON CONFLICT (external_match_id) DO UPDATE SET
               competition_id = excluded.competition_id,
               home_team_id = excluded.home_team_id,
               away_team_id = excluded.away_team_id,
               kickoff_time = excluded.kickoff_time,
               match_status = excluded.match_status,
               raw_status = excluded.raw_status,
               match_minute = excluded.match_minute,
               matchday = excluded.matchday,
               stage = excluded.stage,
               home_score = excluded.home_score,
               away_score = excluded.away_score,
               home_halftime_score = excluded.home_halftime_score,
               away_halftime_score = excluded.away_halftime_score,
               home_penalties = excluded.home_penalties,
               away_penalties = excluded.away_penalties,
               venue = COALESCE(excluded.venue, matches.venue),
               referee = COALESCE(excluded.referee, matches.referee),
               last_updated = excluded.last_updated,
               api_updated_at = COALESCE(excluded.api_updated_at, matches.api_updated_at)
           RETURNING match_id""",
        (m["id"], comp_id, home_id, away_id, kickoff, status, m["status"], minute,
         m.get("matchday") if isinstance(m.get("matchday"), int) else None, m.get("stage"),
         home, away, ht_home, ht_away, pen_home, pen_away, m.get("venue"), referee, now, api_updated),
    ).fetchone()
    if before is not None and (before["match_status"], before["home_score"], before["away_score"],
                               before["match_minute"]) == (status, home, away, minute):
        return row[0], None
    if status == "COMPLETED" and (before is None or before["match_status"] != "COMPLETED"):
        # STANDINGS UPDATE AFTER COMPLETED MATCHES (11.2)
        conn.execute("UPDATE competitions SET standings_stale = 1 WHERE competition_id = ?", (comp_id,))
    change = {
        "id": row[0],
        "competition_id": comp_id,
        "status": status,
        "score": {"home": home, "away": away},
        "minute": minute,
        "new": before is None,
        "status_changed": before is None or before["match_status"] != status,
        "score_changed": before is not None and (before["home_score"], before["away_score"]) != (home, away),
    }
    return row[0], change


def store_matches(conn: sqlite3.Connection, payload: dict, changes: list | None = None) -> dict:
    """Upserts every valid match. Appends one entry per changed match to `changes`."""
    now = utc_now()
    stats = {"received": 0, "stored": 0, "rejected": 0, "changed": 0}
    for m in payload.get("matches", []):
        stats["received"] += 1
        if not validate_match(m):
            stats["rejected"] += 1
            continue
        _, change = upsert_match(conn, m, now)
        stats["stored"] += 1
        if change:
            stats["changed"] += 1
            if changes is not None:
                changes.append(change)
    return stats


def log_sync(conn, operation: str, status: str, error: str | None, elapsed: float) -> None:
    conn.execute(
        "INSERT INTO api_sync_logs (service_name, operation, status, error_message, execution_time) VALUES (?,?,?,?,?)",
        (SERVICE, operation, status, (error or None) and error[:500], round(elapsed, 3)),
    )


class SyncService:
    """Runs syncs and tracks API health for the status banner."""

    def __init__(self, config: Config, client: FootballDataClient, cache, events=None):
        self.config = config
        self.client = client
        self.cache = cache
        self.events = events  # EventBroker or None
        self._write_lock = threading.Lock()
        self.window: tuple[date, date, float] | None = None  # last scheduled fixture window
        # Does the API plan return match details? None = unknown yet.
        self.details_supported: bool | None = None
        self._empty_detail_responses = 0
        self.state = {
            "status": "connecting" if client.configured else "not_configured",
            "last_success": None,
            "last_attempt": None,
            "last_error": None,
        }
        self._load_last_success()

    def _load_last_success(self) -> None:
        try:
            conn = connect(self.config.database_path)
            try:
                row = conn.execute(
                    "SELECT MAX(created_at) FROM api_sync_logs WHERE status = 'success'").fetchone()
                self.state["last_success"] = row[0] if row else None
            finally:
                conn.close()
        except Exception:  # database unavailable: app starts degraded (blueprint 1.1)
            log.warning("Could not read sync history from the database")

    def sync_matches(self, operation: str, date_from: date | None = None, date_to: date | None = None,
                     retry: bool = True, wait: bool = True) -> dict:
        started = time.perf_counter()
        self.state["last_attempt"] = utc_now()
        changes: list[dict] = []
        conn = connect(self.config.database_path)
        try:
            try:
                payload = self.client.get_matches(date_from, date_to, retry=retry, wait=wait)
                with self._write_lock:
                    stats = store_matches(conn, payload, changes)
                    log_sync(conn, operation, "success", None, time.perf_counter() - started)
                    conn.commit()
            except ApiError as exc:
                conn.rollback()
                self._record_failure(exc)
                log_sync(conn, operation, "error", str(exc), time.perf_counter() - started)
                conn.commit()
                raise
            except Exception as exc:
                conn.rollback()
                self.state.update(status="disconnected", last_error="Internal sync error")
                log.exception("Sync %s failed", operation)
                log_sync(conn, operation, "error", f"INTERNAL: {exc}", time.perf_counter() - started)
                conn.commit()
                raise
        finally:
            conn.close()
        self.state.update(status="connected", last_success=utc_now(), last_error=None)
        self.cache.invalidate_prefix("api:")
        if changes:
            self.publish_changes(changes)
        if stats["rejected"]:
            log.warning("%s: rejected %d invalid match records", operation, stats["rejected"])
        log.info("%s: %s", operation, stats)
        return stats

    def live_count(self) -> int:
        placeholders = ",".join("?" * len(LIVE_STATUSES))
        conn = connect(self.config.database_path)
        try:
            return conn.execute(f"SELECT COUNT(*) FROM matches WHERE match_status IN ({placeholders})",
                                LIVE_STATUSES).fetchone()[0]
        finally:
            conn.close()

    def publish_changes(self, changes: list[dict]) -> None:
        """PUBLISH UPDATE TO CONNECTED CLIENTS (11.3). Only sent when data really changed."""
        if self.events is None:
            return
        try:
            self.events.publish("matches", {"changes": changes, "live_count": self.live_count()})
        except Exception:
            log.exception("Publishing live update failed")

    def _record_failure(self, exc: ApiError) -> None:
        status = {NOT_CONFIGURED: "not_configured", AUTH: "auth_error", RATE_LIMIT: "rate_limited"}.get(
            exc.kind, "disconnected")
        self.state.update(status=status, last_error=exc.kind)
        if exc.kind == AUTH:
            # Admin alerting arrives with the admin dashboard (Phase 8); log loudly for now.
            log.error("football-data.org rejected the API key or plan: %s", exc)
        else:
            log.warning("football-data.org sync failed: %s", exc)

    def fixture_window(self) -> tuple[date, date]:
        today = datetime.now(timezone.utc).date()
        return today - timedelta(days=self.config.sync_days_back), today + timedelta(days=self.config.sync_days_ahead)

    def sync_fixture_window(self) -> dict:
        start, end = self.fixture_window()
        stats = self.sync_matches("fixtures", start, end)
        self.window = (start, end, time.monotonic())
        return stats

    def sync_today(self) -> dict:
        return self.sync_matches("live_scores")

    def ensure_range(self, date_from: date, date_to: date) -> None:
        """FETCH_FIXTURES(date): fetch on demand when the range is outside the synced window."""
        if not self.client.configured or date_to < date_from or (date_to - date_from).days > 9:
            return
        if self.window:
            start, end, synced_at = self.window
            if start <= date_from and date_to <= end and time.monotonic() - synced_at < self.config.fixture_sync_hours * 3600:
                return
        key = f"range:{date_from}:{date_to}"
        if self.cache.get(key):
            return
        try:
            self.sync_matches("fixtures_on_demand", date_from, date_to, retry=False, wait=False)
            self.cache.set(key, True, 600)
        except ApiError:
            self.cache.set(key, True, 60)  # don't hammer the API; serve what the DB has

    def needs_fast_polling(self) -> bool:
        """True while a match is live or about to start (blueprint 11.2)."""
        now = datetime.now(timezone.utc)
        placeholders = ",".join("?" * len(LIVE_STATUSES))
        conn = connect(self.config.database_path)
        try:
            row = conn.execute(
                f"""SELECT COUNT(*) FROM matches
                    WHERE match_status IN ({placeholders})
                       OR (match_status = 'SCHEDULED' AND kickoff_time BETWEEN ? AND ?)""",
                (*LIVE_STATUSES, to_utc_string(now - timedelta(hours=3)), to_utc_string(now + timedelta(minutes=15))),
            ).fetchone()
            return bool(row[0])
        finally:
            conn.close()

    # -- match details (Phase 5) ------------------------------------------
    def sync_match_details(self, match_id: int, wait: bool = False) -> dict:
        """FETCH MATCH EVENTS / LINEUPS / STATISTICS for one match. Raises ApiError."""
        started = time.perf_counter()
        conn = connect(self.config.database_path)
        try:
            row = conn.execute("SELECT external_match_id, details_hash FROM matches WHERE match_id = ?",
                               (match_id,)).fetchone()
            if row is None or row["external_match_id"] is None:
                raise ValueError(f"Match {match_id} has no provider id")
            try:
                m = self.client.get_match(row["external_match_id"], wait=wait)
            except ApiError as exc:
                if exc.kind in (AUTH, CLIENT):  # plan doesn't cover it / gone: don't retry soon
                    if exc.kind == AUTH:
                        self.details_supported = False
                    conn.execute("UPDATE matches SET details_checked_at = ? WHERE match_id = ?", (utc_now(), match_id))
                log_sync(conn, "match_details", "error", str(exc), time.perf_counter() - started)
                conn.commit()
                raise
            now = utc_now()
            new_hash = details_mod.details_hash(m)
            with self._write_lock:
                change = None
                if validate_match(m):
                    _, change = upsert_match(conn, m, now)
                teams = details_mod.team_lookup(conn, m)
                events = details_mod.store_events(conn, m, match_id, teams)
                lineups = details_mod.store_lineups(conn, m, match_id, teams)
                stats = details_mod.store_statistics(conn, m, match_id, teams, now)
                status = map_status(m.get("status"))
                # Details stored from ESPN keep their flags when football-data.org sends none.
                conn.execute(
                    """UPDATE matches SET details_checked_at = ?, details_hash = ?,
                           details_final = ?,
                           details_source = CASE WHEN ? OR ? OR ? THEN 'football-data' ELSE details_source END,
                           events_available = CASE WHEN ? THEN 1
                               WHEN details_source = 'espn' THEN events_available ELSE 0 END,
                           lineups_available = CASE WHEN ? THEN 1
                               WHEN EXISTS (SELECT 1 FROM match_lineups l WHERE l.match_id = matches.match_id) THEN 1
                               ELSE 0 END,
                           stats_available = CASE WHEN ? THEN 1
                               WHEN EXISTS (SELECT 1 FROM match_statistics s WHERE s.match_id = matches.match_id) THEN 1
                               ELSE 0 END
                       WHERE match_id = ?""",
                    (now, new_hash, int(status == "COMPLETED"), bool(events), bool(lineups), bool(stats),
                     int(bool(events)), int(bool(lineups)), int(bool(stats)), match_id))
                log_sync(conn, "match_details", "success", None, time.perf_counter() - started)
                conn.commit()
        finally:
            conn.close()

        if events or lineups or stats:
            self.details_supported = True
        elif self.details_supported is not True:
            self._empty_detail_responses += 1
            if self._empty_detail_responses >= 5:
                self.details_supported = False  # plan evidently doesn't include details
        details_changed = new_hash != row["details_hash"]
        if change or details_changed:
            self.cache.invalidate_prefix("api:")
            entry = change or {"id": match_id, "status": status, "score_changed": False, "status_changed": False}
            entry["details_changed"] = details_changed
            self.publish_changes([entry])
        return {"events": bool(events), "lineups": bool(lineups), "statistics": bool(stats),
                "changed": bool(change or details_changed)}

    def detail_candidates(self, limit: int) -> list[int]:
        """Matches whose details are worth a request right now, most urgent first."""
        now = datetime.now(timezone.utc)
        live = ",".join(f"'{s}'" for s in LIVE_STATUSES)
        conn = connect(self.config.database_path)
        try:
            rows = conn.execute(
                f"""SELECT match_id FROM matches
                    WHERE (match_status IN ({live})
                           AND (details_checked_at IS NULL OR details_checked_at < :live_cutoff))
                       OR (match_status = 'SCHEDULED' AND kickoff_time BETWEEN :now AND :soon
                           AND (details_checked_at IS NULL OR details_checked_at < :pre_cutoff))
                       OR (match_status = 'COMPLETED' AND details_final = 0 AND kickoff_time > :recent)
                    ORDER BY CASE WHEN match_status IN ({live}) THEN 0
                                  WHEN match_status = 'SCHEDULED' THEN 1 ELSE 2 END,
                             details_checked_at IS NOT NULL, details_checked_at, kickoff_time DESC
                    LIMIT :limit""",
                {"live_cutoff": to_utc_string(now - timedelta(seconds=self.config.detail_live_seconds)),
                 "now": to_utc_string(now), "soon": to_utc_string(now + timedelta(minutes=75)),
                 "pre_cutoff": to_utc_string(now - timedelta(minutes=10)),
                 "recent": to_utc_string(now - timedelta(days=3)), "limit": limit},
            ).fetchall()
            return [r[0] for r in rows]
        finally:
            conn.close()

    def sync_details_batch(self) -> int:
        """Background job: refresh a few matches per run without blocking on the rate limit."""
        limit = self.config.detail_requests_per_run if self.details_supported is not False else 1
        done = 0
        for match_id in self.detail_candidates(limit):
            try:
                self.sync_match_details(match_id, wait=False)
                done += 1
            except ApiError as exc:
                if exc.kind in (RATE_LIMIT, NETWORK, TIMEOUT, SERVER, NOT_CONFIGURED):
                    break  # try again next run
            except Exception:
                log.exception("Detail sync failed for match %s", match_id)
        return done

    def ensure_details(self, match: dict) -> None:
        """On-demand fetch when someone opens a match whose details were never checked."""
        if not self.client.configured or match["details_checked_at"]:
            return
        soon = to_utc_string(datetime.now(timezone.utc) + timedelta(minutes=75))
        if match["match_status"] == "SCHEDULED" and match["kickoff_time"] > soon:
            return  # lineups aren't out yet; nothing to fetch
        key = f"details:{match['match_id']}"
        if self.cache.get(key):
            return
        self.cache.set(key, True, 300)
        try:
            self.sync_match_details(match["match_id"], wait=False)
        except (ApiError, ValueError):
            pass

    # -- standings and top scorers (Phase 6) ---------------------------
    def sync_competition_tables(self, competition_id: int) -> dict:
        """FETCH_STANDINGS (6.4) + top scorers for one competition. Raises ApiError on failure.
        Two requests; the second is skipped if the first hits the rate limit."""
        from . import standings as standings_mod  # avoid a circular import

        conn = connect(self.config.database_path)
        try:
            comp = conn.execute("SELECT competition_code, season FROM competitions WHERE competition_id = ?",
                                (competition_id,)).fetchone()
            if comp is None or not comp["competition_code"]:
                raise ValueError(f"Competition {competition_id} has no provider code")
            code, season = comp["competition_code"], comp["season"]
            result = {}
            for kind, fetch, store, flag in (
                    ("standings", self.client.get_standings, standings_mod.store_standings, "standings_available"),
                    ("scorers", self.client.get_scorers, standings_mod.store_scorers, "scorers_available")):
                started = time.perf_counter()
                try:
                    payload = fetch(code, wait=False)
                except ApiError as exc:
                    log_sync(conn, kind, "error", f"{code}: {exc}", time.perf_counter() - started)
                    if exc.kind in (AUTH, CLIENT):  # not in this plan / no such resource
                        conn.execute(f"UPDATE competitions SET {flag} = 0, standings_synced_at = ? "
                                     "WHERE competition_id = ?", (utc_now(), competition_id))
                        conn.commit()
                        result[kind] = False
                        continue
                    conn.commit()
                    raise
                with self._write_lock:
                    stored = store(conn, competition_id, payload, utc_now(), season)
                    conn.execute(f"UPDATE competitions SET {flag} = ? WHERE competition_id = ?",
                                 (int(bool(stored)), competition_id))
                    log_sync(conn, kind, "success", None, time.perf_counter() - started)
                    conn.commit()
                result[kind] = bool(stored)
            conn.execute("UPDATE competitions SET standings_synced_at = ?, standings_stale = 0 "
                         "WHERE competition_id = ?", (utc_now(), competition_id))
            conn.commit()
        finally:
            conn.close()
        self.cache.invalidate_prefix("api:")
        if self.events is not None:
            self.events.publish("standings", {"competition_id": competition_id})
        return result

    def standings_candidates(self, limit: int) -> list[int]:
        """Competitions with matches in the current window whose tables are stale or old."""
        now = datetime.now(timezone.utc)
        conn = connect(self.config.database_path)
        try:
            rows = conn.execute(
                """SELECT c.competition_id FROM competitions c
                   WHERE c.is_active = 1 AND c.competition_code IS NOT NULL
                     AND EXISTS (SELECT 1 FROM matches m WHERE m.competition_id = c.competition_id
                                   AND m.kickoff_time BETWEEN :from AND :to)
                     AND (c.standings_synced_at IS NULL
                          OR (c.standings_stale = 1 AND c.standings_available IS NOT 0)
                          OR c.standings_synced_at < CASE WHEN c.standings_available = 0 AND c.scorers_available = 0
                                                          THEN :unsupported_cutoff ELSE :verify_cutoff END)
                   ORDER BY c.standings_synced_at IS NOT NULL, c.standings_stale DESC, c.standings_synced_at
                   LIMIT :limit""",
                {"from": to_utc_string(now - timedelta(days=self.config.sync_days_back + 1)),
                 "to": to_utc_string(now + timedelta(days=self.config.sync_days_ahead + 1)),
                 "verify_cutoff": to_utc_string(now - timedelta(hours=self.config.standings_verify_hours)),
                 "unsupported_cutoff": to_utc_string(now - timedelta(hours=24)),
                 "limit": limit},
            ).fetchall()
            return [r[0] for r in rows]
        finally:
            conn.close()

    def sync_standings_batch(self) -> int:
        done = 0
        for competition_id in self.standings_candidates(self.config.standings_per_run):
            try:
                self.sync_competition_tables(competition_id)
                done += 1
            except ApiError:
                break  # rate limit / network: next run
            except Exception:
                log.exception("Standings sync failed for competition %s", competition_id)
        return done

    def ensure_standings(self, competition_id: int, synced_at: str | None) -> None:
        """On-demand fetch the first time someone opens a table that was never synced."""
        if not self.client.configured or synced_at:
            return
        key = f"standings:{competition_id}"
        if self.cache.get(key):
            return
        self.cache.set(key, True, 300)
        try:
            self.sync_competition_tables(competition_id)
        except (ApiError, ValueError):
            pass

    def purge_old_logs(self, days: int = 14) -> None:
        cutoff = to_utc_string(datetime.now(timezone.utc) - timedelta(days=days))
        conn = connect(self.config.database_path)
        try:
            conn.execute("DELETE FROM api_sync_logs WHERE created_at < ?", (cutoff,))
            conn.commit()
        finally:
            conn.close()
