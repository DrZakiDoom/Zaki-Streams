"""Website settings editable by administrators (10.5) and database backups (Part 13)."""
from __future__ import annotations

import re
import sqlite3
from datetime import datetime, timezone
from pathlib import Path

THEMES = ("crimson-navy", "scarlet-gold", "emerald-silver", "blue-bronze", "yellow-black")

# key -> (validator, description). Values are stored as text.
SETTING_KEYS = ("website_name", "featured_competitions", "default_theme")


def defaults(config) -> dict:
    return {
        "website_name": config.website_name,
        "featured_competitions": ",".join(config.featured_competitions),
        "default_theme": "crimson-navy",
    }


def get_settings(conn, config) -> dict:
    values = defaults(config)
    try:
        for key, value in conn.execute("SELECT key, value FROM settings").fetchall():
            if key in values:
                values[key] = value
    except sqlite3.Error:
        pass
    return values


def featured(conn, config) -> tuple[str, ...]:
    raw = get_settings(conn, config)["featured_competitions"]
    return tuple(c for c in raw.split(",") if c)


def clean_setting(key: str, value) -> str:
    if key not in SETTING_KEYS:
        raise ValueError(f"Unknown setting '{key}'")
    if not isinstance(value, str):
        raise ValueError(f"'{key}' must be text")
    value = value.strip()
    if key == "website_name":
        if not 1 <= len(value) <= 60:
            raise ValueError("Website name must be 1-60 characters")
    elif key == "featured_competitions":
        codes = [c.strip().upper() for c in value.split(",") if c.strip()]
        if len(codes) > 30 or any(not re.fullmatch(r"[A-Z0-9]{2,6}", c) for c in codes):
            raise ValueError("Featured competitions must be codes like PL,CL,BL1")
        value = ",".join(dict.fromkeys(codes))
    elif key == "default_theme" and value not in THEMES:
        raise ValueError(f"Theme must be one of {', '.join(THEMES)}")
    return value


def save_settings(conn, values: dict) -> dict:
    cleaned = {k: clean_setting(k, v) for k, v in values.items()}
    for key, value in cleaned.items():
        conn.execute("""INSERT INTO settings (key, value, updated_at) VALUES (?, ?, strftime('%Y-%m-%dT%H:%M:%SZ','now'))
                        ON CONFLICT(key) DO UPDATE SET value = excluded.value, updated_at = excluded.updated_at""",
                     (key, value))
    return cleaned


# -- backups ------------------------------------------------------------------
def backup_dir(database_path: str) -> Path:
    return Path(database_path).resolve().parent / "backups"


def create_backup(database_path: str, keep: int = 7) -> Path:
    """Consistent online copy using SQLite's backup API, then prune old copies."""
    folder = backup_dir(database_path)
    folder.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    target = folder / f"football-{stamp}.db"
    src = sqlite3.connect(database_path)
    dst = sqlite3.connect(target)
    try:
        src.backup(dst)
    finally:
        dst.close()
        src.close()
    if keep:
        for old in list_backups(database_path)[keep:]:
            (folder / old["name"]).unlink(missing_ok=True)
    return target


def list_backups(database_path: str) -> list[dict]:
    folder = backup_dir(database_path)
    if not folder.is_dir():
        return []
    files = sorted(folder.glob("football-*.db"), reverse=True)
    return [{"name": f.name, "size": f.stat().st_size,
             "created": datetime.fromtimestamp(f.stat().st_mtime, timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")}
            for f in files]
