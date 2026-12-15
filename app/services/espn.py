"""ESPN's public site API: second data source for match details and commentary.

football-data.org stays the source for fixtures, scores and tables. This module
only fills a match's events, lineups, statistics and text commentary, and only
when football-data.org's plan doesn't provide them.

ESPN does not publish or license this API: it is the JSON feed behind espn.com,
used without a key. It can change or disappear without notice, and ESPN's terms
of use don't grant permission to reuse it. It is switched on/off with
ESPN_DETAILS (on by default at the site owner's request) and credited on the page.
Nothing here works around access controls: plain GET requests, a polite request
rate, and nothing is fetched unless someone has the match open.

  * linking  - GET .../{league}/scoreboard?dates=YYYYMMDD (cached), matched to our
               matches by kick-off time and both team names. No match is linked on a
               guess: both names must agree and the pairing must be unambiguous.
  * details  - GET .../{league}/summary?event=N: rosters, key events, box score and
               commentary in one response. Before kick-off every 10 min (lineups),
               while live every ESPN_LIVE_SECONDS, then once more after full time.
"""
from __future__ import annotations

import json
import logging
import re
import socket
import threading
import time
import unicodedata
import urllib.error
import urllib.parse
import urllib.request
from collections import deque
from datetime import date, datetime, timedelta, timezone
from difflib import SequenceMatcher

from ..config import LIVE_STATUSES
from ..db import connect, to_utc_string, utc_now
from .football_api import CLIENT, INVALID, NETWORK, NOT_CONFIGURED, RATE_LIMIT, SERVER, TIMEOUT, ApiError

log = logging.getLogger(__name__)

PROVIDER = "espn"

# football-data.org competition code -> ESPN league slug
LEAGUES = {
    "PL": "eng.1", "ELC": "eng.2", "PD": "esp.1", "BL1": "ger.1", "SA": "ita.1", "FL1": "fra.1",
    "DED": "ned.1", "PPL": "por.1", "BSA": "bra.1", "CL": "uefa.champions", "EL": "uefa.europa",
    "EC": "uefa.euro", "WC": "fifa.world", "KSA": "ksa.1", "CDR": "esp.copa_del_rey",
}

# Competitions not covered by football-data.org's free plan: fixtures and scores come from ESPN.
# Negative external IDs keep them in a separate ID space from football-data.org.
ESPN_SCHEDULE_LEAGUES = {
    "KSA": {
        "slug": "ksa.1",
        "id": -2488,
        "name": "Saudi Pro League",
        "country": "Saudi Arabia",
        "logo": "https://a.espncdn.com/i/leaguelogos/soccer/500/2488.png",
        "type": "LEAGUE",
    },
    "CDR": {
        "slug": "esp.copa_del_rey",
        "id": -3951,
        "name": "Copa del Rey",
        "country": "Spain",
        "logo": "https://a.espncdn.com/i/leaguelogos/soccer/500/3951.png",
        "type": "CUP",
    },
}

_ESPN_STATUS_MAP = {
    "STATUS_SCHEDULED": "TIMED",
    "STATUS_FIRST_HALF": "IN_PLAY",
    "STATUS_HALFTIME": "PAUSED",
    "STATUS_SECOND_HALF": "IN_PLAY",
    "STATUS_OVERTIME": "IN_PLAY",
    "STATUS_EXTRA_TIME": "IN_PLAY",
    "STATUS_PENALTY_SHOOTOUT": "IN_PLAY",
    "STATUS_FULL_TIME": "FINISHED",
    "STATUS_FINAL": "FINISHED",
    "STATUS_FINAL_AET": "FINISHED",
    "STATUS_FINAL_PEN": "FINISHED",
    "STATUS_POSTPONED": "POSTPONED",
    "STATUS_CANCELED": "CANCELLED",
    "STATUS_CANCELLED": "CANCELLED",
    "STATUS_SUSPENDED": "SUSPENDED",
}


def _espn_event_to_match(event: dict, meta: dict, code: str) -> tuple[dict, int] | None:
    """Convert an ESPN scoreboard event into the match payload expected by sync.upsert_match."""
    try:
        eid = int(event.get("id"))
    except (TypeError, ValueError):
        return None
    comp = (event.get("competitions") or [{}])[0] or {}
    competitors = comp.get("competitors") or []
    home_c = next((c for c in competitors if c.get("homeAway") == "home"), None)
    away_c = next((c for c in competitors if c.get("homeAway") == "away"), None)
    if not home_c or not away_c:
        return None

    def team_payload(c: dict) -> dict | None:
        t = c.get("team") or {}
        try:
            tid = int(t.get("id"))
        except (TypeError, ValueError):
            return None
        name = t.get("displayName") or t.get("name")
        if not name:
            return None
        return {
            "id": -tid,
            "name": name,
            "shortName": t.get("shortDisplayName") or name,
            "tla": t.get("abbreviation"),
            "crest": t.get("logo"),
        }

    home_team = team_payload(home_c)
    away_team = team_payload(away_c)
    kickoff = event.get("date") or comp.get("date")
    if not home_team or not away_team or not kickoff:
        return None

    status_obj = comp.get("status") or event.get("status") or {}
    stype = status_obj.get("type") or {}
    state = stype.get("state")
    raw_status = _ESPN_STATUS_MAP.get(stype.get("name") or "")
    if raw_status is None:
        raw_status = {"pre": "TIMED", "in": "IN_PLAY", "post": "FINISHED"}.get(state, "TIMED")

    minute = None
    if state == "in":
        m = re.match(r"(\d+)", str(status_obj.get("displayClock") or ""))
        if m:
            minute = int(m.group(1))

    score = None
    if state in ("in", "post"):
        hs = _int(home_c.get("score"))
        as_ = _int(away_c.get("score"))
        if hs is not None and as_ is not None:
            score = {"fullTime": {"home": hs, "away": as_}}

    season_year = (event.get("season") or {}).get("year")
    season = ({"startDate": f"{int(season_year) - 1}-08-01", "endDate": f"{int(season_year)}-07-01"}
              if isinstance(season_year, int) else None)
    venue = (comp.get("venue") or {}).get("fullName")

    return ({
        "id": -eid,
        "competition": {
            "id": meta["id"],
            "code": code,
            "name": meta["name"],
            "emblem": meta["logo"],
            "type": meta["type"],
        },
        "area": {"name": meta["country"]},
        "season": season,
        "homeTeam": home_team,
        "awayTeam": away_team,
        "utcDate": kickoff,
        "status": raw_status,
        "minute": minute,
        "score": score,
        "venue": venue,
    }, eid)


# -- HTTP client -------------------------------------------------------------
class EspnClient:
    def __init__(self, base_url: str, enabled: bool = True, per_minute: int = 30, timeout: float = 15,
                 opener=None, clock=time.monotonic):
        self.base_url = base_url.rstrip("/")
        self.enabled = enabled
        self.per_minute = per_minute
        self.timeout = timeout
        self._opener = opener or urllib.request.urlopen
        self._clock = clock
        self._lock = threading.Lock()
        self._calls: deque[float] = deque()

    @property
    def configured(self) -> bool:
        return self.enabled

    def requests_last_minute(self) -> int:
        with self._lock:
            now = self._clock()
            return sum(1 for t in self._calls if now - t < 60)

    def _reserve(self) -> None:
        with self._lock:
            now = self._clock()
            while self._calls and now - self._calls[0] >= 60:
                self._calls.popleft()
            if len(self._calls) >= self.per_minute:
                raise ApiError(RATE_LIMIT, "ESPN request budget for this minute used up",
                               retry_after=60 - (now - self._calls[0]))
            self._calls.append(now)

    def request(self, league: str, resource: str, params: dict) -> dict:
        if not self.enabled:
            raise ApiError(NOT_CONFIGURED, "ESPN_DETAILS is off")
        if not re.fullmatch(r"[a-z]+\.[a-z0-9_]+", league or ""):
            raise ApiError(CLIENT, f"Invalid league {league!r}")
        self._reserve()
        url = f"{self.base_url}/{league}/{resource}?{urllib.parse.urlencode(params)}"
        req = urllib.request.Request(url, headers={"Accept": "application/json",
                                                   "User-Agent": "football-platform/0.1"})
        try:
            with self._opener(req, timeout=self.timeout) as resp:
                body = resp.read()
        except urllib.error.HTTPError as exc:
            status = exc.code
            if status == 429:
                raise ApiError(RATE_LIMIT, "HTTP 429", status, retry_after=120) from None
            raise ApiError(SERVER if status >= 500 else CLIENT, f"HTTP {status}", status) from None
        except (socket.timeout, TimeoutError):
            raise ApiError(TIMEOUT, f"Request to {resource} timed out") from None
        except urllib.error.URLError as exc:
            if isinstance(exc.reason, (socket.timeout, TimeoutError)):
                raise ApiError(TIMEOUT, f"Request to {resource} timed out") from None
            raise ApiError(NETWORK, f"Network error: {exc.reason}") from None
        try:
            data = json.loads(body.decode("utf-8"))
        except (ValueError, UnicodeDecodeError):
            raise ApiError(INVALID, "Response was not valid JSON") from None
        if not isinstance(data, dict):
            raise ApiError(INVALID, "Unexpected response shape")
        return data

    def scoreboard(self, league: str, day: date) -> list:
        data = self.request(league, "scoreboard", {"dates": day.strftime("%Y%m%d")})
        events = data.get("events")
        if not isinstance(events, list):
            raise ApiError(INVALID, "Scoreboard has no 'events' list")
        return events

    def summary(self, league: str, event_id: int) -> dict:
        data = self.request(league, "summary", {"event": int(event_id)})
        header = data.get("header") or {}
        if str(header.get("id")) != str(int(event_id)):
            raise ApiError(INVALID, "Summary does not match the requested event")
        return data


# -- linking our matches to ESPN events --------------------------------------
STOP_WORDS = {"fc", "cf", "afc", "sc", "ac", "as", "ss", "ssc", "us", "cd", "ud", "sd", "rc", "rcd", "fk", "sk",
              "bk", "sv", "club", "de", "da", "do", "del", "la", "le", "calcio", "football", "futbol", "cp", "1"}


def normalize(name: str | None) -> str:
    if not name:
        return ""
    text = unicodedata.normalize("NFKD", name).encode("ascii", "ignore").decode().lower()
    text = text.replace("&", " and ")
    tokens = [t for t in re.split(r"[^a-z0-9]+", text) if t and t not in STOP_WORDS]
    return " ".join(tokens)


def name_similarity(names: list[str | None], others: list[str | None]) -> float:
    best = 0.0
    for raw_b in others:
        b = normalize(raw_b)
        for raw_a in names:
            a = normalize(raw_a)
            if not a or not b:
                continue
            if a == b:
                return 1.0
            ta, tb = set(a.split()), set(b.split())
            if ta <= tb or tb <= ta:
                best = max(best, 0.9)
            best = max(best, SequenceMatcher(None, a, b).ratio())
    return best


def _parse_time(value: str | None) -> datetime | None:
    if not value:
        return None
    text = str(value).replace("Z", "+00:00")
    if re.fullmatch(r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}\+00:00", text):
        text = text.replace("+00:00", ":00+00:00")  # ESPN omits seconds: 2026-12-13T14:00Z
    try:
        dt = datetime.fromisoformat(text)
    except ValueError:
        return None
    return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)


def _sides(event: dict) -> dict:
    comp = ((event.get("competitions") or [{}])[0]) or {}
    out = {}
    for c in comp.get("competitors") or []:
        if isinstance(c, dict) and c.get("homeAway") in ("home", "away"):
            t = c.get("team") or {}
            out[c["homeAway"]] = [t.get("displayName"), t.get("shortDisplayName"), t.get("name"), t.get("location")]
    return out


LINK_THRESHOLD = 0.72
KICKOFF_TOLERANCE = timedelta(minutes=30)


def find_event(match: dict, events: list) -> int | None:
    """ESPN event id for one of our matches, or None when no single event clearly fits."""
    kickoff = _parse_time(match["kickoff_time"])
    if kickoff is None:
        return None
    home = [match["home_name"], match["home_short"]]
    away = [match["away_name"], match["away_short"]]
    scored = []
    for ev in events:
        if not isinstance(ev, dict):
            continue
        when = _parse_time(ev.get("date"))
        try:
            eid = int(ev.get("id"))
        except (TypeError, ValueError):
            continue
        if when is None or abs(when - kickoff) > KICKOFF_TOLERANCE:
            continue
        sides = _sides(ev)
        score = min(name_similarity(home, sides.get("home", [])), name_similarity(away, sides.get("away", [])))
        if score >= LINK_THRESHOLD:
            scored.append((score, eid))
    scored.sort(reverse=True)
    if not scored or (len(scored) > 1 and scored[1][0] >= scored[0][0] - 0.05):
        return None  # nothing fits, or two events fit about equally well: don't guess
    return scored[0][1]


# -- storing a summary ---------------------------------------------------------
def _int(value) -> int | None:
    if isinstance(value, bool) or value is None:
        return None
    if isinstance(value, int):
        return value
    if isinstance(value, float):
        return int(value) if value.is_integer() else None
    if isinstance(value, str) and value.strip().isdigit():
        return int(value.strip())
    return None


def _num(value) -> float | None:
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def position_group(abbr: str | None) -> str | None:
    """ESPN's detailed position (G, CD-L, LB, DM, AM-R, F ...) -> the four groups the site sorts by."""
    a = (abbr or "").upper()
    if not a or a == "SUB":
        return None
    if a in ("G", "GK"):
        return "Goalkeeper"
    if a in ("F", "CF", "ST", "LF", "RF", "LW", "RW", "SS") or a.startswith("CF"):
        return "Offence"
    if "M" in a:
        return "Midfield"
    if "D" in a or "B" in a or a == "SW":
        return "Defence"
    return None


def upsert_player(conn, athlete, team_id, position=None, shirt=None) -> int | None:
    if not isinstance(athlete, dict) or not athlete.get("displayName"):
        return None
    name = str(athlete["displayName"])[:120]
    pid = _int(athlete.get("id"))
    if pid is None:  # no id: reuse a same-named player of this team rather than duplicating
        row = conn.execute("SELECT player_id FROM players WHERE player_name = ? AND team_id IS ? "
                           "AND espn_player_id IS NULL AND external_player_id IS NULL", (name, team_id)).fetchone()
        if row:
            return row[0]
        return conn.execute("INSERT INTO players (player_name, position, team_id, shirt_number) VALUES (?, ?, ?, ?)",
                            (name, position, team_id, shirt)).lastrowid
    return conn.execute(
        """INSERT INTO players (espn_player_id, player_name, position, team_id, shirt_number)
           VALUES (?, ?, ?, ?, ?)
           ON CONFLICT (espn_player_id) DO UPDATE SET
               player_name = excluded.player_name,
               position = COALESCE(excluded.position, players.position),
               team_id = COALESCE(excluded.team_id, players.team_id),
               shirt_number = COALESCE(excluded.shirt_number, players.shirt_number)
           RETURNING player_id""", (pid, name, position, team_id, shirt)).fetchone()[0]


def team_map(summary: dict, match) -> dict:
    """ESPN team id -> our team id, using home/away from the summary header."""
    side_col = {"home": match["home_team_id"], "away": match["away_team_id"]}
    comps = (((summary.get("header") or {}).get("competitions") or [{}])[0] or {}).get("competitors") or []
    out = {}
    for c in comps:
        tid = str(((c or {}).get("team") or {}).get("id") or "")
        if tid and c.get("homeAway") in side_col and side_col[c["homeAway"]] is not None:
            out[tid] = side_col[c["homeAway"]]
    return out


MINUTE_RE = re.compile(r"(\d+)'?\s*(?:\+\s*(\d+))?")


def parse_minute(clock: dict | None) -> tuple[int | None, int | None]:
    clock = clock or {}
    m = MINUTE_RE.match(str(clock.get("displayValue") or "").strip())
    if m:
        return int(m.group(1)), (int(m.group(2)) if m.group(2) else None)
    value = _num(clock.get("value"))
    return (int(value // 60) + 1 if value else None), None


def event_kind(type_slug: str, text: str) -> str | None:
    t, txt = type_slug.lower(), text.lower()
    if "own" in t and "goal" in t:
        return "OWN_GOAL"
    if t.startswith("penalty") and ("missed" in t or "saved" in t):
        return "MISSED_PENALTY"
    if t.startswith("penalty") and "scored" in t:
        return "PENALTY"
    if t.startswith("goal"):
        return "OWN_GOAL" if "own goal" in txt else "GOAL"
    if "red" in t and "card" in t:
        return "RED_CARD"
    if "yellow" in t and "card" in t:
        return "RED_CARD" if "second yellow" in txt else "YELLOW_CARD"
    if t == "substitution":
        return "SUBSTITUTION"
    return None


def store_events(conn, summary: dict, match_id: int, teams: dict) -> bool | None:
    key_events = summary.get("keyEvents")
    if not isinstance(key_events, list):
        return None
    rows = []
    for e in key_events:
        if not isinstance(e, dict) or e.get("shootout"):
            continue
        kind = event_kind(str((e.get("type") or {}).get("type") or ""), str(e.get("text") or ""))
        if kind is None:
            continue
        minute, extra = parse_minute(e.get("clock"))
        team_id = teams.get(str((e.get("team") or {}).get("id") or ""))
        people = [p.get("athlete") for p in e.get("participants") or [] if isinstance(p, dict)]
        first = people[0] if people else None
        second = people[1] if len(people) > 1 else None
        desc = None
        if kind == "SUBSTITUTION":  # ESPN lists the player coming on first ("X replaces Y")
            player, related = upsert_player(conn, first, team_id), upsert_player(conn, second, team_id)
        elif kind == "GOAL":
            player, related = upsert_player(conn, first, team_id), upsert_player(conn, second, team_id)
        elif kind in ("YELLOW_CARD", "RED_CARD"):
            player, related = upsert_player(conn, first, team_id), None
            if kind == "RED_CARD" and "second yellow" in str(e.get("text") or "").lower():
                desc = "Second yellow card"
        else:
            player, related = upsert_player(conn, first, None), None
        rows.append((match_id, team_id, player, related, kind, minute, extra, desc))
    conn.execute("DELETE FROM match_events WHERE match_id = ?", (match_id,))
    conn.executemany(
        """INSERT INTO match_events (match_id, team_id, player_id, related_player_id, event_type,
                                     event_minute, additional_time, event_description)
           VALUES (?, ?, ?, ?, ?, ?, ?, ?)""", rows)
    return True


def store_lineups(conn, summary: dict, match_id: int, teams: dict) -> bool | None:
    found = False
    for block in summary.get("rosters") or []:
        if not isinstance(block, dict):
            continue
        team_id = teams.get(str((block.get("team") or {}).get("id") or ""))
        players = [p for p in block.get("roster") or [] if isinstance(p, dict)]
        if team_id is None or not any(p.get("starter") for p in players):
            continue
        found = True
        conn.execute("DELETE FROM match_lineups WHERE match_id = ? AND team_id = ?", (match_id, team_id))
        for p in players:
            abbr = str((p.get("position") or {}).get("abbreviation") or "").upper()[:8] or None
            position = position_group(abbr)
            shirt = _int(p.get("jersey"))
            player_id = upsert_player(conn, p.get("athlete"), team_id, position, shirt)
            if player_id is None:
                continue
            starter = bool(p.get("starter"))
            place = _int(p.get("formationPlace"))
            conn.execute(
                """INSERT OR REPLACE INTO match_lineups
                       (match_id, team_id, player_id, formation, position, is_starting, is_captain, shirt_number,
                        detail_position, formation_place)
                   VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                (match_id, team_id, player_id, block.get("formation"), position, int(starter),
                 int(p.get("captain") is True), shirt, abbr if starter and abbr != "SUB" else None,
                 place if starter and place else None))
    return True if found else None


STAT_COLUMNS = {"totalShots": "shots", "shotsOnTarget": "shots_on_target", "wonCorners": "corners",
                "foulsCommitted": "fouls", "offsides": "offsides", "yellowCards": "yellow_cards",
                "redCards": "red_cards", "totalPasses": "passes"}
STAT_EXTRA = {"saves": "saves", "blockedShots": "blocked_shots", "accuratePasses": "accurate_passes",
              "totalCrosses": "crosses", "totalTackles": "tackles", "interceptions": "interceptions",
              "effectiveClearance": "clearances", "totalLongBalls": "long_balls"}


def store_statistics(conn, summary: dict, match_id: int, teams: dict, now: str) -> bool | None:
    found = False
    for block in (summary.get("boxscore") or {}).get("teams") or []:
        if not isinstance(block, dict):
            continue
        team_id = teams.get(str((block.get("team") or {}).get("id") or ""))
        raw = {s.get("name"): s.get("displayValue") for s in block.get("statistics") or [] if isinstance(s, dict)}
        if team_id is None or not raw:
            continue
        values = {col: _int(raw.get(src)) for src, col in STAT_COLUMNS.items()}
        possession = _num(raw.get("possessionPct"))
        values["possession"] = round(possession) if possession is not None else None
        accurate, total = _int(raw.get("accuratePasses")), _int(raw.get("totalPasses"))
        values["pass_accuracy"] = round(accurate * 100 / total) if accurate is not None and total else None
        extra = {col: _int(raw.get(src)) for src, col in STAT_EXTRA.items() if _int(raw.get(src)) is not None}
        if all(v is None for v in values.values()) and not extra:
            continue
        found = True
        cols = list(values)
        conn.execute(
            f"""INSERT INTO match_statistics (match_id, team_id, {', '.join(cols)}, extra_json, last_updated)
                VALUES (?, ?, {', '.join('?' * len(cols))}, ?, ?)
                ON CONFLICT (match_id, team_id) DO UPDATE SET
                    {', '.join(f'{c} = excluded.{c}' for c in cols)},
                    extra_json = excluded.extra_json, last_updated = excluded.last_updated""",
            (match_id, team_id, *values.values(), json.dumps(extra) if extra else None, now))
    return True if found else None


def store_commentary(conn, summary: dict, match_id: int) -> bool | None:
    items = summary.get("commentary")
    if not isinstance(items, list):
        return None
    rows = []
    for i, c in enumerate(items):
        if not isinstance(c, dict) or not str(c.get("text") or "").strip():
            continue
        seq = _int(c.get("sequence"))
        rows.append((match_id, seq if seq is not None else i,
                     str((c.get("time") or {}).get("displayValue") or "")[:12] or None, str(c["text"]).strip()[:1000]))
    conn.execute("DELETE FROM match_commentary WHERE match_id = ?", (match_id,))
    conn.executemany("INSERT OR REPLACE INTO match_commentary (match_id, sequence, minute, text) VALUES (?, ?, ?, ?)",
                     rows)
    return True if rows else None


# -- the service ---------------------------------------------------------------
MATCH_COLUMNS = """m.match_id, m.kickoff_time, m.match_status, m.home_team_id, m.away_team_id,
    m.details_source, m.sup_event_id, m.sup_link_checked_at, m.sup_checked_at, m.sup_final, m.sup_status,
    c.competition_code, h.team_name AS home_name, h.short_name AS home_short,
    a.team_name AS away_name, a.short_name AS away_short"""
MATCH_FROM = """FROM matches m JOIN competitions c ON c.competition_id = m.competition_id
                LEFT JOIN teams h ON h.team_id = m.home_team_id
                LEFT JOIN teams a ON a.team_id = m.away_team_id"""


class SupplementService:
    """Fills match details and commentary from ESPN for matches people are looking at."""

    WATCH_SECONDS = 180       # a match counts as "being viewed" this long after its details were requested
    RELINK_SECONDS = 3 * 3600
    PRE_MATCH_SECONDS = 600   # lineup checks before kick-off
    POST_MATCH_SECONDS = 300  # re-check spacing after full time until ESPN marks it complete

    def __init__(self, config, client: EspnClient, sync, cache):
        self.config = config
        self.client = client
        self.sync = sync
        self.cache = cache
        self._lock = threading.Lock()
        self._busy: set[int] = set()
        self._watched: dict[int, float] = {}
        self.paused_until = 0.0
        self.state = {"status": "ready" if client.configured else "off", "last_success": None, "last_error": None}

    @property
    def enabled(self) -> bool:
        return self.client.configured

    def status(self) -> dict:
        return {**self.state, "provider": PROVIDER, "enabled": self.enabled,
                "requests_last_minute": self.client.requests_last_minute() if self.enabled else None,
                "watched_matches": len(self._watched)}

    # -- scheduling ------------------------------------------------------
    def _load(self, conn, match_id: int):
        return conn.execute(f"SELECT {MATCH_COLUMNS} {MATCH_FROM} WHERE m.match_id = ?", (match_id,)).fetchone()

    def _due(self, m, now: datetime) -> bool:
        if m["details_source"] == "football-data":
            return False  # football-data.org already provides details for this match
        if m["home_team_id"] is None or m["away_team_id"] is None or m["sup_status"] == "not_covered":
            return False
        kickoff = _parse_time(m["kickoff_time"])
        if kickoff is None:
            return False
        status = m["match_status"]
        if status == "SCHEDULED":
            if kickoff - now > timedelta(minutes=75):
                return False
            gap = self.PRE_MATCH_SECONDS
        elif status in LIVE_STATUSES:
            gap = self.config.espn_live_seconds
        elif status == "COMPLETED":
            if m["sup_final"]:
                return False
            gap = self.POST_MATCH_SECONDS
        else:
            return False
        if m["sup_event_id"] is None:
            last = _parse_time(m["sup_link_checked_at"])
            return last is None or (now - last).total_seconds() >= self.RELINK_SECONDS
        last = _parse_time(m["sup_checked_at"])
        return last is None or (now - last).total_seconds() >= gap

    def on_view(self, match_id: int) -> None:
        """Called when someone opens a match's details. Refreshes now if due."""
        if not self.enabled:
            return
        self._watched[match_id] = time.monotonic()
        self.refresh(match_id)

    def refresh_watched(self) -> int:
        """Scheduler job: keep matches that are being viewed up to date."""
        if not self.enabled:
            return 0
        cutoff = time.monotonic() - self.WATCH_SECONDS
        for mid, seen in list(self._watched.items()):
            if seen < cutoff:
                self._watched.pop(mid, None)
        return sum(1 for mid in list(self._watched) if self.refresh(mid))

    # -- work --------------------------------------------------------------
    def refresh(self, match_id: int) -> bool:
        """Link (if needed) and fetch details for one match. True if new data was stored."""
        if time.monotonic() < self.paused_until:
            return False
        with self._lock:
            if match_id in self._busy:
                return False
            self._busy.add(match_id)
        try:
            return self._refresh(match_id)
        except ApiError as exc:
            self._fail(exc)
            return False
        except Exception:
            log.exception("ESPN refresh failed for match %s", match_id)
            self.state.update(status="error", last_error="INTERNAL")
            return False
        finally:
            with self._lock:
                self._busy.discard(match_id)

    def _fail(self, exc: ApiError) -> None:
        if exc.kind == RATE_LIMIT:
            self.state.update(status="rate_limited", last_error=str(exc))
            self.paused_until = time.monotonic() + (exc.retry_after or 60)
        elif exc.kind == NOT_CONFIGURED:
            self.state.update(status="off")
        else:
            self.state.update(status="error", last_error=str(exc))
            if exc.kind == CLIENT and exc.status in (401, 403):
                self.paused_until = time.monotonic() + 900  # ESPN refused us: back off, don't push
            log.warning("ESPN request failed: %s", exc)

    def _refresh(self, match_id: int) -> bool:
        conn = connect(self.config.database_path)
        try:
            m = self._load(conn, match_id)
            now = datetime.now(timezone.utc)
            if m is None or not self._due(m, now):
                return False
            league = LEAGUES.get((m["competition_code"] or "").upper())
            if league is None:
                self._mark(conn, match_id, sup_status="not_covered", sup_link_checked_at=utc_now())
                return False
            event_id = m["sup_event_id"]
            if event_id is None:
                event_id = self._link(conn, m, league)
                if event_id is None:
                    return False
            summary = self.client.summary(league, event_id)
            changed = self._store(conn, m, summary)
        finally:
            conn.close()
        self.state.update(status="connected", last_success=utc_now(), last_error=None)
        if changed:
            self.sync.cache.invalidate_prefix("api:")
            self.sync.publish_changes([{"id": match_id, "status": m["match_status"], "score_changed": False,
                                        "status_changed": False, "details_changed": True}])
        return changed

    # -- overdue results ------------------------------------------------------
    OVERDUE_AFTER = timedelta(minutes=150)

    def fix_overdue_results(self) -> int:
        """football-data.org can keep serving an old pre-match copy of a finished match for a day or
        more. For matches that kicked off over 2.5 h ago (last 3 days) and still show as not started,
        take the final score from ESPN once ESPN marks the game complete. A newer football-data.org
        copy still replaces it whenever one arrives. Returns how many results were filled in."""
        if not self.enabled or time.monotonic() < self.paused_until:
            return 0
        now = datetime.now(timezone.utc)
        codes = list(LEAGUES)
        conn = connect(self.config.database_path)
        try:
            rows = conn.execute(
                f"SELECT {MATCH_COLUMNS} {MATCH_FROM} WHERE m.match_status = 'SCHEDULED' "
                f"AND m.kickoff_time BETWEEN ? AND ? AND m.home_team_id IS NOT NULL AND m.away_team_id IS NOT NULL "
                f"AND c.competition_code IN ({','.join('?' * len(codes))})",
                (to_utc_string(now - timedelta(days=3)), to_utc_string(now - self.OVERDUE_AFTER), *codes)).fetchall()
            fixed = []
            for m in rows:
                try:
                    change = self._fix_one(conn, m)
                except ApiError as exc:
                    self._fail(exc)
                    break
                if change:
                    fixed.append(change)
        finally:
            conn.close()
        if fixed:
            self.sync.cache.invalidate_prefix("api:")
            self.sync.publish_changes(fixed)
            log.info("Filled %d overdue results from ESPN", len(fixed))
        return len(fixed)

    def _fix_one(self, conn, m) -> dict | None:
        league = LEAGUES[(m["competition_code"] or "").upper()]
        event_id = m["sup_event_id"] or self._link(conn, m, league)
        if event_id is None:
            return None
        summary = self.client.summary(league, event_id)
        comp = (((summary.get("header") or {}).get("competitions") or [{}])[0] or {})
        st = (comp.get("status") or {}).get("type") or {}
        if not (st.get("completed") or st.get("state") == "post"):
            return None
        scores = {}
        for c in comp.get("competitors") or []:
            try:
                scores[c.get("homeAway")] = int(str(c.get("score")).strip())
            except (TypeError, ValueError):
                return None
        if set(scores) != {"home", "away"}:
            return None
        with self.sync._write_lock:
            cur = conn.execute(
                """UPDATE matches SET match_status = 'COMPLETED', raw_status = 'FINISHED', match_minute = NULL,
                       home_score = ?, away_score = ?, last_updated = ?
                   WHERE match_id = ? AND match_status = 'SCHEDULED'""",
                (scores["home"], scores["away"], utc_now(), m["match_id"]))
            if cur.rowcount:
                conn.execute("UPDATE competitions SET standings_stale = 1 WHERE competition_id = "
                             "(SELECT competition_id FROM matches WHERE match_id = ?)", (m["match_id"],))
            conn.commit()
        if not cur.rowcount:
            return None
        self._store(conn, self._load(conn, m["match_id"]), summary)  # events, lineups, stats too
        return {"id": m["match_id"], "status": "COMPLETED", "score": {"home": scores["home"], "away": scores["away"]},
                "minute": None, "new": False, "status_changed": True, "score_changed": True}

    def _mark(self, conn, match_id: int, **cols) -> None:
        sets = ", ".join(f"{k} = ?" for k in cols)
        with self.sync._write_lock:
            conn.execute(f"UPDATE matches SET {sets} WHERE match_id = ?", (*cols.values(), match_id))
            conn.commit()

    def _events_for(self, league: str, day: date) -> list:
        key = f"espn:sb:{league}:{day.isoformat()}"
        events = self.cache.get(key)
        if events is None:
            events = self.client.scoreboard(league, day)
            self.cache.set(key, events, 3600)
        return events

    def _link(self, conn, m, league: str) -> int | None:
        """Link this match, and every other unlinked match of ours in the same scoreboard."""
        kickoff = _parse_time(m["kickoff_time"])
        found = None
        # ESPN's scoreboard dates follow US time, so a late kick-off can sit under the previous day.
        for day in (kickoff.date(), kickoff.date() - timedelta(days=1)):
            events = self._events_for(league, day)
            found = self._link_events(conn, m, events, league)
            if found is not None:
                return found
        self._mark(conn, m["match_id"], sup_status="no_match", sup_link_checked_at=utc_now())
        return None

    def _link_events(self, conn, m, events: list, league: str) -> int | None:
        kickoff = _parse_time(m["kickoff_time"])
        start = to_utc_string(kickoff - timedelta(days=1))
        end = to_utc_string(kickoff + timedelta(days=1))
        codes = [code for code, slug in LEAGUES.items() if slug == league]
        rows = conn.execute(
            f"SELECT {MATCH_COLUMNS} {MATCH_FROM} WHERE m.sup_event_id IS NULL AND m.kickoff_time BETWEEN ? AND ? "
            f"AND c.competition_code IN ({','.join('?' * len(codes))})", (start, end, *codes)).fetchall()
        now = utc_now()
        found = None
        with self.sync._write_lock:
            for row in rows:
                eid = find_event(row, events)
                if eid is None or conn.execute("SELECT 1 FROM matches WHERE sup_event_id = ?", (eid,)).fetchone():
                    continue
                conn.execute("UPDATE matches SET sup_event_id = ?, sup_link_checked_at = ?, sup_status = 'linked' "
                             "WHERE match_id = ?", (eid, now, row["match_id"]))
                if row["match_id"] == m["match_id"]:
                    found = eid
            conn.commit()
        return found

    def _store(self, conn, m, summary: dict) -> bool:
        match_id = m["match_id"]
        teams = team_map(summary, m)
        status = (((((summary.get("header") or {}).get("competitions") or [{}])[0] or {}).get("status") or {})
                  .get("type") or {})
        state = status.get("state")
        final = bool(status.get("completed")) or state == "post"
        before = self._snapshot(conn, match_id)
        now = utc_now()
        with self.sync._write_lock:
            started = state in ("in", "post")
            events = store_events(conn, summary, match_id, teams) if started else None
            lineups = store_lineups(conn, summary, match_id, teams)
            stats = store_statistics(conn, summary, match_id, teams, now) if started else None
            commentary = store_commentary(conn, summary, match_id)
            conn.execute(
                """UPDATE matches SET sup_checked_at = ?, sup_final = ?, sup_status = 'linked',
                       details_source = CASE WHEN ? OR ? OR ? OR ? THEN 'espn' ELSE details_source END,
                       events_available = CASE WHEN ? THEN 1 ELSE events_available END,
                       lineups_available = CASE WHEN ? THEN 1 ELSE lineups_available END,
                       stats_available = CASE WHEN ? THEN 1 ELSE stats_available END
                   WHERE match_id = ?""",
                (now, int(final), bool(events), bool(lineups), bool(stats), bool(commentary),
                 bool(events), bool(lineups), bool(stats), match_id))
            conn.commit()
        return self._snapshot(conn, match_id) != before

    # -- standalone league schedules (e.g. Saudi Pro League via ESPN) --------
    def sync_schedule_window(self, days_back: int | None = None, days_ahead: int | None = None) -> int:
        """Sync fixtures for ESPN-only leagues across the configured date window."""
        if not self.enabled or time.monotonic() < self.paused_until:
            return 0
        back = self.config.sync_days_back if days_back is None else days_back
        ahead = self.config.sync_days_ahead if days_ahead is None else days_ahead
        today = datetime.now(timezone.utc).date()
        days = [today + timedelta(days=offset) for offset in range(-back, ahead + 1)]
        return self._sync_schedule_days(days)

    def sync_schedule_today(self) -> int:
        """Refresh today's (and yesterday's late) matches for ESPN-only leagues."""
        if not self.enabled or time.monotonic() < self.paused_until:
            return 0
        today = datetime.now(timezone.utc).date()
        return self._sync_schedule_days([today - timedelta(days=1), today], refresh=True)

    def ensure_range(self, date_from: date, date_to: date) -> None:
        """On-demand sync when a visitor opens a date range on the schedule page."""
        if not self.enabled or time.monotonic() < self.paused_until:
            return
        total = min((date_to - date_from).days + 1, 14)
        days = [date_from + timedelta(days=i) for i in range(max(0, total))
                if self.cache.get(f"espn:sched:{(date_from + timedelta(days=i)).isoformat()}") is None]
        if days:
            self._sync_schedule_days(days)

    def _sync_schedule_days(self, days: list[date], refresh: bool = False) -> int:
        from .sync import upsert_match
        now = utc_now()
        changes = []
        conn = connect(self.config.database_path)
        try:
            for code, meta in ESPN_SCHEDULE_LEAGUES.items():
                slug = meta["slug"]
                for day in days:
                    try:
                        if refresh:
                            events = self.client.scoreboard(slug, day)
                            self.cache.set(f"espn:sb:{slug}:{day.isoformat()}", events, 3600)
                        else:
                            events = self._events_for(slug, day)
                    except ApiError as exc:
                        self._fail(exc)
                        return len(changes)
                    self.cache.set(f"espn:sched:{day.isoformat()}", True, 600)
                    with self.sync._write_lock:
                        for event in events:
                            converted = _espn_event_to_match(event, meta, code)
                            if converted is None:
                                continue
                            payload, eid = converted
                            mid, change = upsert_match(conn, payload, now)
                            conn.execute(
                                "UPDATE matches SET sup_event_id = ?, sup_status = 'linked' "
                                "WHERE match_id = ? AND sup_event_id IS NULL",
                                (eid, mid),
                            )
                            if change is not None:
                                changes.append(change)
                        conn.commit()
        finally:
            conn.close()
        self.state.update(status="connected", last_success=utc_now(), last_error=None)
        if changes:
            self.sync.cache.invalidate_prefix("api:")
            self.sync.publish_changes(changes)
        return len(changes)

    @staticmethod
    def _snapshot(conn, match_id: int) -> tuple:
        def rows(sql):
            return [tuple(r) for r in conn.execute(sql, (match_id,))]
        return (rows("SELECT event_type, event_minute, additional_time, player_id, related_player_id, team_id "
                     "FROM match_events WHERE match_id = ? ORDER BY event_id"),
                rows("SELECT team_id, player_id, is_starting, is_captain, formation FROM match_lineups "
                     "WHERE match_id = ? ORDER BY team_id, player_id"),
                rows("SELECT team_id, possession, shots, shots_on_target, corners, fouls, offsides, "
                     "yellow_cards, red_cards, passes, pass_accuracy, extra_json "
                     "FROM match_statistics WHERE match_id = ? ORDER BY team_id"),
                rows("SELECT sequence, minute, text FROM match_commentary WHERE match_id = ? ORDER BY sequence"))
