"""Application configuration (blueprint 1.2), loaded from environment / .env."""
from __future__ import annotations

import os
import secrets
from dataclasses import dataclass, field, replace
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent.parent
FRONTEND_DIR = BASE_DIR / "frontend"

MATCH_STATUSES = (
    "SCHEDULED", "LIVE", "HALFTIME", "SECOND_HALF", "EXTRA_TIME", "PENALTIES",
    "COMPLETED", "POSTPONED", "CANCELLED", "SUSPENDED",
)
LIVE_STATUSES = ("LIVE", "HALFTIME", "SECOND_HALF", "EXTRA_TIME", "PENALTIES")


def load_env_file(path: Path) -> None:
    """Minimal .env loader. Real environment variables always win."""
    if not path.exists():
        return
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        os.environ.setdefault(key.strip(), value.strip().strip('"').strip("'"))


def _bool(value: str | None, default: bool) -> bool:
    if value is None or value == "":
        return default
    return value.strip().lower() in ("1", "true", "yes", "on")


def _int(value: str | None, default: int) -> int:
    try:
        return int(value) if value not in (None, "") else default
    except ValueError:
        return default


def _secret(value: str | None) -> str:
    """A placeholder or short SECRET_KEY is replaced with a random one (sessions then reset on restart)."""
    value = (value or "").strip()
    if len(value) < 32 or value.lower().startswith("change-me"):
        return secrets.token_hex(32)
    return value


@dataclass(frozen=True)
class Config:
    website_name: str = "Zaki Streams"
    api_key: str = ""
    api_base_url: str = "https://api.football-data.org/v4"
    rate_limit_per_minute: int = 10
    featured_competitions: tuple[str, ...] = ("PL", "PD", "BL1", "SA", "FL1", "CL", "CDR", "DED", "PPL", "ELC", "BSA", "EC", "WC", "KSA")
    enable_scheduler: bool = True
    live_poll_seconds: int = 30
    idle_poll_seconds: int = 300
    fixture_sync_hours: int = 6
    sync_days_back: int = 2
    sync_days_ahead: int = 7
    max_live_clients: int = 100
    detail_live_seconds: int = 60
    detail_requests_per_run: int = 3
    standings_per_run: int = 2
    standings_verify_hours: int = 12
    # ESPN public site API (unofficial): second source for events, lineups, statistics, commentary
    espn_enabled: bool = True
    espn_base_url: str = "https://site.api.espn.com/apis/site/v2/sports/soccer"
    espn_live_seconds: int = 60
    # YouTube highlights from official channels' public feeds
    highlights_enabled: bool = True
    seed_competitions: bool = True      # list CL / Copa del Rey even with no matches in the window
    highlight_country: str = "PK"       # only store highlights YouTube allows in this country
    # video (Phase 7)
    playback_token_seconds: int = 300
    country_header: str = ""            # e.g. CF-IPCountry when behind Cloudflare
    stream_check_seconds: int = 120
    allow_insecure_streams: bool = False
    # security (Phases 8 + 10)
    cookie_secure: bool = False
    force_https: bool = False
    trust_proxy_hops: int = 0
    public_rate_limit_per_minute: int = 300
    session_hours: int = 8
    # backups (Part 13)
    backup_keep: int = 7
    database_path: str = str(BASE_DIR / "instance" / "football.db")
    secret_key: str = field(default_factory=lambda: secrets.token_hex(32))
    host: str = "127.0.0.1"
    port: int = 5000

    @classmethod
    def from_env(cls, env_file: Path | None = BASE_DIR / ".env", **overrides) -> "Config":
        if env_file is not None:
            load_env_file(env_file)
        e = os.environ.get
        db_path = e("DATABASE_PATH") or "instance/football.db"
        if not os.path.isabs(db_path):
            db_path = str(BASE_DIR / db_path)
        cfg = cls(
            website_name=e("WEBSITE_NAME") or cls.website_name,
            api_key=(e("FOOTBALL_DATA_API_KEY") or "").strip(),
            api_base_url=(e("FOOTBALL_DATA_BASE_URL") or cls.api_base_url).rstrip("/"),
            rate_limit_per_minute=max(1, _int(e("API_RATE_LIMIT_PER_MINUTE"), 10)),
            enable_scheduler=_bool(e("ENABLE_SCHEDULER"), True),
            live_poll_seconds=max(15, _int(e("LIVE_POLL_SECONDS"), 30)),
            idle_poll_seconds=max(60, _int(e("IDLE_POLL_SECONDS"), 300)),
            fixture_sync_hours=max(1, _int(e("FIXTURE_SYNC_HOURS"), 6)),
            # football-data.org allows at most a 10-day dateFrom/dateTo window.
            sync_days_back=min(max(0, _int(e("SYNC_DAYS_BACK"), 2)), 9),
            sync_days_ahead=min(max(0, _int(e("SYNC_DAYS_AHEAD"), 7)), 9),
            max_live_clients=max(0, _int(e("MAX_LIVE_CLIENTS"), 100)),
            detail_live_seconds=max(30, _int(e("DETAIL_LIVE_SECONDS"), 60)),
            detail_requests_per_run=min(max(1, _int(e("DETAIL_REQUESTS_PER_RUN"), 3)), 8),
            standings_per_run=min(max(1, _int(e("STANDINGS_PER_RUN"), 2)), 5),
            standings_verify_hours=max(1, _int(e("STANDINGS_VERIFY_HOURS"), 12)),
            espn_enabled=_bool(e("ESPN_DETAILS"), True),
            espn_base_url=(e("ESPN_BASE_URL") or cls.espn_base_url).rstrip("/"),
            espn_live_seconds=max(30, _int(e("ESPN_LIVE_SECONDS"), 60)),
            highlights_enabled=_bool(e("YOUTUBE_HIGHLIGHTS"), True),
            highlight_country=(e("HIGHLIGHT_COUNTRY") or cls.highlight_country).strip().upper(),
            playback_token_seconds=min(max(30, _int(e("PLAYBACK_TOKEN_SECONDS"), 300)), 3600),
            country_header=(e("COUNTRY_HEADER") or "").strip(),
            stream_check_seconds=max(30, _int(e("STREAM_CHECK_SECONDS"), 120)),
            allow_insecure_streams=_bool(e("ALLOW_INSECURE_STREAMS"), False),
            cookie_secure=_bool(e("COOKIE_SECURE"), False),
            force_https=_bool(e("FORCE_HTTPS"), False),
            trust_proxy_hops=min(max(0, _int(e("TRUST_PROXY_HOPS"), 0)), 5),
            public_rate_limit_per_minute=max(0, _int(e("PUBLIC_RATE_LIMIT_PER_MINUTE"), 300)),
            session_hours=min(max(1, _int(e("SESSION_HOURS"), 8)), 72),
            backup_keep=min(max(0, _int(e("BACKUP_KEEP"), 7)), 90),
            database_path=db_path,
            secret_key=_secret(e("SECRET_KEY")),
            host=e("HOST") or "127.0.0.1",
            port=_int(e("PORT"), 5000),
        )
        if cfg.sync_days_back + cfg.sync_days_ahead > 9:
            cfg = replace(cfg, sync_days_ahead=9 - cfg.sync_days_back)
        return replace(cfg, **overrides) if overrides else cfg
