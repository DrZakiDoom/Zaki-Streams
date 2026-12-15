"""SQLite connection helpers."""
from __future__ import annotations

import sqlite3
from datetime import datetime, timezone
from pathlib import Path

SCHEMA_PATH = Path(__file__).with_name("schema.sql")


def utc_now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def to_utc_string(dt: datetime) -> str:
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def connect(path: str) -> sqlite3.Connection:
    conn = sqlite3.connect(path, timeout=10)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    conn.execute("PRAGMA busy_timeout = 10000")
    return conn


# Columns added after a table first shipped. CREATE TABLE IF NOT EXISTS doesn't
# touch existing tables, so older databases get them here.
MIGRATIONS = {
    "matches": [
        ("details_checked_at", "TEXT"), ("details_hash", "TEXT"),
        ("details_final", "INTEGER NOT NULL DEFAULT 0"), ("events_available", "INTEGER"),
        ("lineups_available", "INTEGER"), ("stats_available", "INTEGER"),
        ("details_source", "TEXT"), ("sup_event_id", "INTEGER"), ("sup_link_checked_at", "TEXT"),
        ("sup_checked_at", "TEXT"), ("sup_final", "INTEGER NOT NULL DEFAULT 0"), ("sup_status", "TEXT"),
        ("api_updated_at", "TEXT"),  # football-data.org's own lastUpdated for the stored data
    ],
    "players": [("espn_player_id", "INTEGER")],
    "match_lineups": [("shirt_number", "INTEGER"), ("detail_position", "TEXT"), ("formation_place", "INTEGER")],
    "match_statistics": [("extra_json", "TEXT")],
    "competitions": [
        ("standings_synced_at", "TEXT"), ("standings_stale", "INTEGER NOT NULL DEFAULT 0"),
        ("standings_available", "INTEGER"), ("scorers_available", "INTEGER"),
    ],
    "standings": [("stage", "TEXT"), ("group_name", "TEXT"), ("form", "TEXT")],
    "stream_sources": [
        ("content_kind", "TEXT NOT NULL DEFAULT 'LIVE'"), ("failure_count", "INTEGER NOT NULL DEFAULT 0"),
        ("last_error", "TEXT"),
    ],
}


def migrate(conn: sqlite3.Connection) -> list[str]:
    added = []
    for table, columns in MIGRATIONS.items():
        existing = {row[1] for row in conn.execute(f"PRAGMA table_info({table})")}
        for name, decl in columns:
            if name not in existing:
                conn.execute(f"ALTER TABLE {table} ADD COLUMN {name} {decl}")
                added.append(f"{table}.{name}")
    if "match_lineups.detail_position" in added:
        # Pitch view needs exact positions: let ESPN lineups already stored be fetched once more.
        conn.execute("UPDATE matches SET sup_final = 0, sup_checked_at = NULL WHERE details_source = 'espn'")
    # indexes on migrated columns (ALTER TABLE can't add UNIQUE itself)
    conn.execute("CREATE UNIQUE INDEX IF NOT EXISTS idx_players_espn ON players (espn_player_id)")
    conn.execute("CREATE UNIQUE INDEX IF NOT EXISTS idx_matches_sup ON matches (sup_event_id)")
    # API-Football (tried briefly, then replaced by ESPN) left these; nothing uses them any more
    for index in ("idx_players_af", "idx_matches_af"):
        conn.execute(f"DROP INDEX IF EXISTS {index}")
    return added


def init_db(path: str) -> None:
    """Create the database file and tables. Raises if the database is unusable."""
    Path(path).parent.mkdir(parents=True, exist_ok=True)
    conn = connect(path)
    try:
        conn.execute("PRAGMA journal_mode = WAL")
        conn.executescript(SCHEMA_PATH.read_text(encoding="utf-8"))
        migrate(conn)
        conn.execute("SELECT 1").fetchone()
        conn.commit()
    finally:
        conn.close()
