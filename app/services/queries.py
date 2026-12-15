"""Read-side queries used by the public API. Returns plain dicts for JSON."""
from __future__ import annotations

import json

from ..config import LIVE_STATUSES
from ..db import utc_now

GROUPS = {
    "live": LIVE_STATUSES,
    "upcoming": ("SCHEDULED", "POSTPONED", "SUSPENDED", "CANCELLED"),
    "results": ("COMPLETED",),
}

MATCH_SELECT = """
SELECT m.*,
       c.competition_name, c.competition_code, c.competition_logo, c.country AS competition_country,
       hm.team_name AS home_name, hm.short_name AS home_short, hm.tla AS home_tla, hm.team_logo AS home_logo,
       aw.team_name AS away_name, aw.short_name AS away_short, aw.tla AS away_tla, aw.team_logo AS away_logo,
       (SELECT COUNT(*) FROM stream_sources s
         WHERE s.match_id = m.match_id AND s.availability_status = 'ACTIVE'
           AND (s.expires_at IS NULL OR s.expires_at > :now)) AS active_streams
FROM matches m
JOIN competitions c ON c.competition_id = m.competition_id
LEFT JOIN teams hm ON hm.team_id = m.home_team_id
LEFT JOIN teams aw ON aw.team_id = m.away_team_id
"""


def status_group(status: str) -> str:
    for name, statuses in GROUPS.items():
        if status in statuses:
            return name
    return "other"


def _team(row, side: str) -> dict:
    if row[f"{side}_team_id"] is None:
        return {"id": None, "name": "TBD", "short_name": "TBD", "tla": None, "logo": None}
    return {
        "id": row[f"{side}_team_id"],
        "name": row[f"{side}_name"],
        "short_name": row[f"{side}_short"] or row[f"{side}_name"],
        "tla": row[f"{side}_tla"],
        "logo": row[f"{side}_logo"],
    }


def serialize_match(row) -> dict:
    return {
        "id": row["match_id"],
        "competition": {
            "id": row["competition_id"],
            "name": row["competition_name"],
            "code": row["competition_code"],
            "logo": row["competition_logo"],
            "country": row["competition_country"],
        },
        "home": _team(row, "home"),
        "away": _team(row, "away"),
        "kickoff": row["kickoff_time"],
        "status": row["match_status"],
        "status_group": status_group(row["match_status"]),
        "minute": row["match_minute"],
        "matchday": row["matchday"],
        "stage": row["stage"],
        "score": {
            "home": row["home_score"], "away": row["away_score"],
            "ht_home": row["home_halftime_score"], "ht_away": row["away_halftime_score"],
            "pen_home": row["home_penalties"], "pen_away": row["away_penalties"],
        },
        "venue": row["venue"],
        "referee": row["referee"],
        "has_stream": bool(row["active_streams"]),
        "last_updated": row["last_updated"],
    }


def list_matches(conn, group=None, start=None, end=None, competition_id=None, team=None,
                 limit=100, descending=False) -> list[dict]:
    where, params = [], {"now": utc_now()}
    if group:
        statuses = GROUPS[group]
        names = [f":s{i}" for i in range(len(statuses))]
        where.append(f"m.match_status IN ({','.join(names)})")
        params.update({f"s{i}": s for i, s in enumerate(statuses)})
    if start:
        where.append("m.kickoff_time >= :start")
        params["start"] = start
    if end:
        where.append("m.kickoff_time < :end")
        params["end"] = end
    if competition_id:
        where.append("m.competition_id = :comp")
        params["comp"] = competition_id
    if team:
        where.append("""(hm.team_name LIKE :team ESCAPE '\\' OR hm.short_name LIKE :team ESCAPE '\\'
                         OR aw.team_name LIKE :team ESCAPE '\\' OR aw.short_name LIKE :team ESCAPE '\\')""")
        params["team"] = like_pattern(team)
    sql = MATCH_SELECT + (" WHERE " + " AND ".join(where) if where else "")
    sql += f" ORDER BY m.kickoff_time {'DESC' if descending else 'ASC'}, m.match_id LIMIT :limit"
    params["limit"] = limit
    return [serialize_match(r) for r in conn.execute(sql, params)]


def get_match(conn, match_id: int) -> dict | None:
    row = conn.execute(MATCH_SELECT + " WHERE m.match_id = :id", {"id": match_id, "now": utc_now()}).fetchone()
    return serialize_match(row) if row else None


POSITION_ORDER = {"goalkeeper": 0, "defence": 1, "defender": 1, "midfield": 2, "midfielder": 2,
                  "offence": 3, "attacker": 3, "forward": 3}
STAT_FIELDS = ("possession", "shots", "shots_on_target", "corners", "fouls", "offsides",
               "yellow_cards", "red_cards", "passes", "pass_accuracy")


def _flag(value):
    return None if value is None else bool(value)


def get_match_details(conn, match_id: int) -> dict | None:
    """Events, lineups and statistics for one match (blueprint 4.2-4.4)."""
    m = conn.execute(
        """SELECT match_id, home_team_id, away_team_id, details_checked_at,
                  events_available, lineups_available, stats_available, details_source, sup_status
           FROM matches WHERE match_id = ?""", (match_id,)).fetchone()
    if m is None:
        return None

    def side(team_id):
        if team_id is None:
            return None
        return "home" if team_id == m["home_team_id"] else "away" if team_id == m["away_team_id"] else None

    events = [
        {"type": r["event_type"], "minute": r["event_minute"], "additional_time": r["additional_time"],
         "side": side(r["team_id"]), "player": r["player_name"], "related_player": r["related_name"],
         "description": r["event_description"]}
        for r in conn.execute(
            """SELECT e.*, p.player_name, rp.player_name AS related_name
               FROM match_events e
               LEFT JOIN players p ON p.player_id = e.player_id
               LEFT JOIN players rp ON rp.player_id = e.related_player_id
               WHERE e.match_id = ?
               ORDER BY e.event_minute IS NULL, e.event_minute, COALESCE(e.additional_time, 0), e.event_id""",
            (match_id,))
    ]

    # What each player did, for the markers on the pitch view (goals, cards, subs)
    marks: dict[int, dict] = {}

    def mark(pid):
        return marks.setdefault(pid, {"goals": 0, "own_goals": 0, "yellow": False, "red": False,
                                      "sub_on": None, "sub_off": None})
    for r in conn.execute("SELECT player_id, related_player_id, event_type, event_minute FROM match_events "
                          "WHERE match_id = ? ORDER BY event_minute, event_id", (match_id,)):
        kind, pid, rel = r["event_type"], r["player_id"], r["related_player_id"]
        if pid is not None and kind in ("GOAL", "PENALTY"):
            mark(pid)["goals"] += 1
        elif pid is not None and kind == "OWN_GOAL":
            mark(pid)["own_goals"] += 1
        elif pid is not None and kind == "YELLOW_CARD":
            mark(pid)["yellow"] = True
        elif pid is not None and kind == "RED_CARD":
            mark(pid)["red"] = True
        elif kind == "SUBSTITUTION":
            if pid is not None:
                mark(pid)["sub_on"] = r["event_minute"]
            if rel is not None:
                mark(rel)["sub_off"] = r["event_minute"]

    lineups = {"home": None, "away": None}
    for r in conn.execute(
            """SELECT l.*, p.player_name, p.external_player_id FROM match_lineups l
               JOIN players p ON p.player_id = l.player_id WHERE l.match_id = ?""", (match_id,)):
        s = side(r["team_id"])
        if s is None:
            continue
        team = lineups[s] or {"formation": r["formation"], "starting": [], "bench": []}
        lineups[s] = team
        team["starting" if r["is_starting"] else "bench"].append(
            {"name": r["player_name"], "number": r["shirt_number"], "position": r["position"],
             "captain": bool(r["is_captain"]), "role": r["detail_position"], "place": r["formation_place"],
             "events": marks.get(r["player_id"])})
    for team in filter(None, lineups.values()):
        team["starting"].sort(key=lambda p: (POSITION_ORDER.get((p["position"] or "").lower(), 9), p["number"] or 99))
        team["bench"].sort(key=lambda p: p["number"] or 99)

    statistics = None
    for r in conn.execute("SELECT * FROM match_statistics WHERE match_id = ?", (match_id,)):
        s = side(r["team_id"])
        if s is None:
            continue
        statistics = statistics or {"home": None, "away": None}
        values = {f: r[f] for f in STAT_FIELDS}
        values["extra"] = json.loads(r["extra_json"]) if r["extra_json"] else {}
        statistics[s] = values

    return {
        "checked_at": m["details_checked_at"],
        "source": m["details_source"],          # 'football-data' / 'espn' / None
        "coverage": m["sup_status"],            # ESPN: linked / no_match / not_covered / None
        "available": {"events": _flag(m["events_available"]), "lineups": _flag(m["lineups_available"]),
                      "statistics": _flag(m["stats_available"])},
        "events": events,
        "lineups": lineups,
        "statistics": statistics,
        # newest first, as sent by the provider (never written by us)
        "commentary": [{"minute": r["minute"], "text": r["text"]} for r in conn.execute(
            "SELECT minute, text FROM match_commentary WHERE match_id = ? ORDER BY sequence DESC", (match_id,))],
    }


def serialize_competition(row) -> dict:
    return {
        "id": row["competition_id"], "name": row["competition_name"], "code": row["competition_code"],
        "logo": row["competition_logo"], "country": row["country"], "season": row["season"],
        "type": row["competition_type"],
        "has_table": _flag(row["standings_available"]),
        "has_scorers": _flag(row["scorers_available"]),
        "tables_updated": row["standings_synced_at"],
    }


def _latest_season(conn, table: str, competition_id: int) -> str | None:
    row = conn.execute(f"SELECT season FROM {table} WHERE competition_id = ? ORDER BY last_updated DESC LIMIT 1",
                       (competition_id,)).fetchone()
    return row[0] if row else None


def _team_ref(row) -> dict:
    return {"id": row["team_id"], "name": row["team_name"], "short_name": row["short_name"] or row["team_name"],
            "tla": row["tla"], "logo": row["team_logo"]}


def get_standings(conn, competition_id: int) -> dict:
    """LOAD_COMPETITION_STANDINGS (7.3). Uses the provider's official position (which applies
    each league's own tie-breakers) and falls back to points, goal difference, goals scored."""
    season = _latest_season(conn, "standings", competition_id)
    groups: dict = {}
    if season:
        for r in conn.execute(
                """SELECT s.*, t.team_name, t.short_name, t.tla, t.team_logo
                   FROM standings s JOIN teams t ON t.team_id = s.team_id
                   WHERE s.competition_id = ? AND s.season = ?
                   ORDER BY s.group_name IS NOT NULL, s.group_name, s.position IS NULL, s.position,
                            s.points DESC, s.goal_difference DESC, s.goals_for DESC, t.team_name""",
                (competition_id, season)):
            g = groups.setdefault(r["group_name"], {"name": r["group_name"], "stage": r["stage"], "rows": []})
            g["rows"].append({
                "position": r["position"], "team": _team_ref(r),
                "played": r["played"], "won": r["won"], "drawn": r["drawn"], "lost": r["lost"],
                "goals_for": r["goals_for"], "goals_against": r["goals_against"],
                "goal_difference": r["goal_difference"], "points": r["points"],
                "form": [f for f in (r["form"] or "").replace(" ", "").split(",") if f in ("W", "D", "L")],
            })
    return {"season": season, "groups": list(groups.values())}


def get_scorers(conn, competition_id: int) -> dict:
    season = _latest_season(conn, "top_scorers", competition_id)
    rows = []
    if season:
        rows = [{
            "rank": r["rank"], "player": {"id": r["player_id"], "name": r["player_name"], "nationality": r["nationality"]},
            "team": _team_ref(r) if r["team_id"] else None,
            "goals": r["goals"], "assists": r["assists"], "penalties": r["penalties"], "played": r["played_matches"],
        } for r in conn.execute(
            """SELECT s.*, p.player_name, p.nationality, t.team_name, t.short_name, t.tla, t.team_logo
               FROM top_scorers s JOIN players p ON p.player_id = s.player_id
               LEFT JOIN teams t ON t.team_id = s.team_id
               WHERE s.competition_id = ? AND s.season = ? ORDER BY s.rank""", (competition_id, season))]
    return {"season": season, "scorers": rows}


def get_competition_teams(conn, competition_id: int) -> list[dict]:
    """Teams from the current table, or else every team seen in this competition's matches."""
    season = _latest_season(conn, "standings", competition_id)
    if season:
        rows = conn.execute(
            """SELECT t.* FROM standings s JOIN teams t ON t.team_id = s.team_id
               WHERE s.competition_id = ? AND s.season = ? ORDER BY t.team_name""", (competition_id, season))
    else:
        rows = conn.execute(
            """SELECT DISTINCT t.* FROM teams t JOIN matches m
                 ON t.team_id IN (m.home_team_id, m.away_team_id)
               WHERE m.competition_id = ? ORDER BY t.team_name""", (competition_id,))
    return [_team_ref(r) for r in rows]


def list_competitions(conn, featured: tuple[str, ...] = ()) -> list[dict]:
    rows = conn.execute(
        """SELECT c.*, (SELECT COUNT(*) FROM matches m WHERE m.competition_id = c.competition_id) AS match_count
           FROM competitions c WHERE c.is_active = 1 ORDER BY c.competition_name""").fetchall()
    order = {code: i for i, code in enumerate(featured)}
    result = []
    for r in rows:
        item = serialize_competition(r)
        item["match_count"] = r["match_count"]
        item["featured"] = r["competition_code"] in order
        result.append(item)
    result.sort(key=lambda c: (order.get(c["code"], len(order)), c["name"]))
    return result


def get_competition(conn, competition_id: int) -> dict | None:
    row = conn.execute("SELECT * FROM competitions WHERE competition_id = ?", (competition_id,)).fetchone()
    return serialize_competition(row) if row else None


def like_pattern(text: str) -> str:
    escaped = text.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
    return f"%{escaped}%"


def search(conn, q: str) -> dict:
    pattern = like_pattern(q)
    teams = [
        {"id": r["team_id"], "name": r["team_name"], "short_name": r["short_name"], "logo": r["team_logo"]}
        for r in conn.execute(
            """SELECT * FROM teams WHERE team_name LIKE ? ESCAPE '\\' OR short_name LIKE ? ESCAPE '\\'
                  OR tla LIKE ? ESCAPE '\\' ORDER BY team_name LIMIT 20""", (pattern, pattern, pattern))
    ]
    competitions = [
        serialize_competition(r) for r in conn.execute(
            """SELECT * FROM competitions WHERE competition_name LIKE ? ESCAPE '\\'
                  OR competition_code LIKE ? ESCAPE '\\' OR country LIKE ? ESCAPE '\\'
               ORDER BY competition_name LIMIT 20""", (pattern, pattern, pattern))
    ]
    matches = list_matches(conn, team=q, limit=20)
    return {"teams": teams, "competitions": competitions, "matches": matches,
            "players": []}  # players arrive with player data (Phase 5/8)
