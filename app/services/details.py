"""Match details from football-data.org GET /v4/matches/{id} (blueprint 4.2-4.4, 6.6).

The provider only includes goals/bookings/substitutions, lineups and statistics
on plans that cover them. A section the response leaves out is recorded as
"not provided" and nothing is filled in for it.
"""
from __future__ import annotations

import hashlib
import json

GOAL_TYPES = {"OWN": "OWN_GOAL", "PENALTY": "PENALTY"}
CARD_TYPES = {"YELLOW": "YELLOW_CARD", "RED": "RED_CARD", "YELLOW_RED": "RED_CARD"}

# provider statistic key -> match_statistics column
STAT_COLUMNS = {
    "ball_possession": "possession",
    "shots": "shots",
    "shots_on_goal": "shots_on_target",
    "corner_kicks": "corners",
    "fouls": "fouls",
    "offsides": "offsides",
    "yellow_cards": "yellow_cards",
    "red_cards": "red_cards",
    "passes": "passes",
    "pass_accuracy": "pass_accuracy",
}


def _int(value) -> int | None:
    if isinstance(value, bool):
        return None
    if isinstance(value, int):
        return value
    if isinstance(value, float):
        return round(value)
    if isinstance(value, str):
        try:
            return round(float(value.strip().rstrip("%")))
        except ValueError:
            return None
    return None


def _ext_id(obj) -> int | None:
    return obj.get("id") if isinstance(obj, dict) and isinstance(obj.get("id"), int) else None


def details_hash(m: dict) -> str:
    def side(key):
        t = m.get(key) or {}
        return {k: t.get(k) for k in ("formation", "lineup", "bench", "statistics")}
    blob = {k: m.get(k) for k in ("goals", "bookings", "substitutions")}
    blob["home"], blob["away"] = side("homeTeam"), side("awayTeam")
    return hashlib.sha1(json.dumps(blob, sort_keys=True, default=str).encode()).hexdigest()


def upsert_player(conn, person, team_id=None, position=None, shirt=None) -> int | None:
    pid = _ext_id(person)
    if pid is None or not person.get("name"):
        return None
    row = conn.execute(
        """INSERT INTO players (external_player_id, player_name, nationality, position, team_id, shirt_number)
           VALUES (?, ?, ?, ?, ?, ?)
           ON CONFLICT (external_player_id) DO UPDATE SET
               player_name = excluded.player_name,
               nationality = COALESCE(excluded.nationality, players.nationality),
               position = COALESCE(excluded.position, players.position),
               team_id = COALESCE(excluded.team_id, players.team_id),
               shirt_number = COALESCE(excluded.shirt_number, players.shirt_number)
           RETURNING player_id""",
        (pid, person["name"], person.get("nationality"), position, team_id, shirt),
    ).fetchone()
    return row[0]


def team_lookup(conn, m: dict) -> dict[int, int]:
    """external team id -> internal team id, for the two teams of this match."""
    out = {}
    for key in ("homeTeam", "awayTeam"):
        ext = _ext_id(m.get(key))
        if ext is not None:
            row = conn.execute("SELECT team_id FROM teams WHERE external_team_id = ?", (ext,)).fetchone()
            if row:
                out[ext] = row[0]
    return out


def store_events(conn, m: dict, match_id: int, teams: dict) -> bool | None:
    """Replace the match timeline. Returns None if the response has no event data at all."""
    if not any(isinstance(m.get(k), list) for k in ("goals", "bookings", "substitutions")):
        return None
    rows = []
    for g in m.get("goals") or []:
        if not isinstance(g, dict):
            continue
        score = g.get("score") if isinstance(g.get("score"), dict) else {}
        desc = f"{score['home']}-{score['away']}" if _int(score.get("home")) is not None and _int(score.get("away")) is not None else None
        rows.append((match_id, teams.get(_ext_id(g.get("team"))), upsert_player(conn, g.get("scorer")),
                     upsert_player(conn, g.get("assist")), GOAL_TYPES.get(g.get("type"), "GOAL"),
                     _int(g.get("minute")), _int(g.get("injuryTime")), desc))
    for b in m.get("bookings") or []:
        if not isinstance(b, dict) or b.get("card") not in CARD_TYPES:
            continue
        rows.append((match_id, teams.get(_ext_id(b.get("team"))), upsert_player(conn, b.get("player")), None,
                     CARD_TYPES[b["card"]], _int(b.get("minute")), _int(b.get("injuryTime")),
                     "Second yellow card" if b["card"] == "YELLOW_RED" else None))
    for s in m.get("substitutions") or []:
        if not isinstance(s, dict):
            continue
        rows.append((match_id, teams.get(_ext_id(s.get("team"))), upsert_player(conn, s.get("playerIn")),
                     upsert_player(conn, s.get("playerOut")), "SUBSTITUTION",
                     _int(s.get("minute")), _int(s.get("injuryTime")), None))
    conn.execute("DELETE FROM match_events WHERE match_id = ?", (match_id,))
    conn.executemany(
        """INSERT INTO match_events (match_id, team_id, player_id, related_player_id, event_type,
                                     event_minute, additional_time, event_description)
           VALUES (?, ?, ?, ?, ?, ?, ?, ?)""", rows)
    return True


def store_lineups(conn, m: dict, match_id: int, teams: dict) -> bool | None:
    """Replace lineups for each team that has one. None if neither team has a lineup yet."""
    found = False
    for key in ("homeTeam", "awayTeam"):
        t = m.get(key) or {}
        team_id = teams.get(_ext_id(t))
        lineup = t.get("lineup") if isinstance(t.get("lineup"), list) else []
        bench = t.get("bench") if isinstance(t.get("bench"), list) else []
        if team_id is None or not lineup:
            continue
        found = True
        captain = _ext_id(t.get("captain"))
        conn.execute("DELETE FROM match_lineups WHERE match_id = ? AND team_id = ?", (match_id, team_id))
        for starting, group in ((1, lineup), (0, bench)):
            for p in group:
                if not isinstance(p, dict):
                    continue
                shirt = _int(p.get("shirtNumber"))
                player_id = upsert_player(conn, p, team_id, p.get("position"), shirt)
                if player_id is None:
                    continue
                conn.execute(
                    """INSERT OR REPLACE INTO match_lineups
                           (match_id, team_id, player_id, formation, position, is_starting, is_captain, shirt_number)
                       VALUES (?, ?, ?, ?, ?, ?, ?, ?)""",
                    (match_id, team_id, player_id, t.get("formation"), p.get("position"), starting,
                     int(captain is not None and captain == p.get("id")), shirt))
    return True if found else None


def store_statistics(conn, m: dict, match_id: int, teams: dict, now: str) -> bool | None:
    found = False
    for key in ("homeTeam", "awayTeam"):
        t = m.get(key) or {}
        team_id = teams.get(_ext_id(t))
        stats = t.get("statistics")
        if team_id is None or not isinstance(stats, dict) or not stats:
            continue
        found = True
        values = {col: _int(stats.get(src)) for src, col in STAT_COLUMNS.items()}
        extra = {k: _int(v) for k, v in stats.items() if k not in STAT_COLUMNS and _int(v) is not None}
        cols = list(values)
        conn.execute(
            f"""INSERT INTO match_statistics (match_id, team_id, {', '.join(cols)}, extra_json, last_updated)
                VALUES (?, ?, {', '.join('?' * len(cols))}, ?, ?)
                ON CONFLICT (match_id, team_id) DO UPDATE SET
                    {', '.join(f'{c} = excluded.{c}' for c in cols)},
                    extra_json = excluded.extra_json, last_updated = excluded.last_updated""",
            (match_id, team_id, *values.values(), json.dumps(extra) if extra else None, now))
    return True if found else None
