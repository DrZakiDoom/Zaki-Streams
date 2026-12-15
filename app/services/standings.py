"""League tables and top scorers (blueprint 6.4, 7.2, 7.3).

Source: football-data.org GET /v4/competitions/{code}/standings and /scorers.
Only the overall ("TOTAL") tables are stored; home/away splits are skipped.
Each sync replaces the competition season's rows, so removed teams never linger.
"""
from __future__ import annotations

from .details import _int, upsert_player
from .sync import _season_label, upsert_team


def _season(payload: dict, fallback: str | None) -> str | None:
    return _season_label(payload.get("season")) or fallback


def _group(value) -> str | None:
    """Real groups look like GROUP_A / "Group A". The live API also sends "Matchday" for plain league
    tables, which is not a group and would otherwise be shown as a table title."""
    if isinstance(value, str) and value.strip().upper().startswith("GROUP"):
        return value.strip()
    return None


def store_standings(conn, competition_id: int, payload: dict, now: str, fallback_season: str | None) -> int | None:
    """Returns rows stored, or None when the provider has no table (e.g. a knock-out cup)."""
    season = _season(payload, fallback_season)
    if season is None:
        return None
    rows = []
    for block in payload.get("standings") or []:
        if not isinstance(block, dict) or block.get("type", "TOTAL") != "TOTAL":
            continue
        for r in block.get("table") or []:
            if not isinstance(r, dict) or not isinstance(r.get("team"), dict):
                continue
            team_id = upsert_team(conn, r["team"], now)
            if team_id is None:
                continue
            rows.append((competition_id, season, team_id, _int(r.get("playedGames")), _int(r.get("won")),
                         _int(r.get("draw")), _int(r.get("lost")), _int(r.get("goalsFor")),
                         _int(r.get("goalsAgainst")), _int(r.get("goalDifference")), _int(r.get("points")),
                         _int(r.get("position")), block.get("stage"), _group(block.get("group")),
                         r.get("form") if isinstance(r.get("form"), str) else None, now))
    if not rows:
        return None
    conn.execute("DELETE FROM standings WHERE competition_id = ? AND season = ?", (competition_id, season))
    conn.executemany(
        """INSERT OR REPLACE INTO standings (competition_id, season, team_id, played, won, drawn, lost,
               goals_for, goals_against, goal_difference, points, position, stage, group_name, form, last_updated)
           VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""", rows)
    conn.execute("UPDATE competitions SET season = ? WHERE competition_id = ?", (season, competition_id))
    return len(rows)


def store_scorers(conn, competition_id: int, payload: dict, now: str, fallback_season: str | None) -> int | None:
    season = _season(payload, fallback_season)
    if season is None:
        return None
    rows = []
    rank = 0
    for s in payload.get("scorers") or []:
        if not isinstance(s, dict):
            continue
        team_id = upsert_team(conn, s["team"], now) if isinstance(s.get("team"), dict) else None
        player = s.get("player") if isinstance(s.get("player"), dict) else None
        player_id = upsert_player(conn, player, team_id, player.get("section") or player.get("position") if player else None,
                                  _int(player.get("shirtNumber")) if player else None)
        if player_id is None:
            continue
        rank += 1
        rows.append((competition_id, season, player_id, team_id, rank, _int(s.get("goals")),
                     _int(s.get("assists")), _int(s.get("penalties")), _int(s.get("playedMatches")), now))
    conn.execute("DELETE FROM top_scorers WHERE competition_id = ? AND season = ?", (competition_id, season))
    if not rows:
        return None
    conn.executemany(
        """INSERT OR REPLACE INTO top_scorers (competition_id, season, player_id, team_id, rank, goals, assists,
               penalties, played_matches, last_updated) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""", rows)
    return len(rows)
