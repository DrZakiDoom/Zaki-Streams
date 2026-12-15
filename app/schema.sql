-- Zaki Streams schema (blueprint Part 2).
-- Internal INTEGER primary keys; external API ids stored separately and unique.
-- All timestamps are UTC ISO-8601 strings: YYYY-MM-DDTHH:MM:SSZ

CREATE TABLE IF NOT EXISTS users (
    user_id         INTEGER PRIMARY KEY AUTOINCREMENT,
    username        TEXT NOT NULL UNIQUE,
    email           TEXT NOT NULL UNIQUE,
    password_hash   TEXT NOT NULL,
    role            TEXT NOT NULL DEFAULT 'admin' CHECK (role IN ('admin', 'editor')),
    account_status  TEXT NOT NULL DEFAULT 'active' CHECK (account_status IN ('active', 'disabled')),
    created_at      TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ', 'now')),
    updated_at      TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ', 'now'))
);

CREATE TABLE IF NOT EXISTS competitions (
    competition_id          INTEGER PRIMARY KEY AUTOINCREMENT,
    external_competition_id INTEGER UNIQUE,
    competition_code        TEXT,
    competition_name        TEXT NOT NULL,
    competition_logo        TEXT,
    country                 TEXT,
    season                  TEXT,
    competition_type        TEXT,
    is_active               INTEGER NOT NULL DEFAULT 1,
    last_updated            TEXT,
    -- standings / scorers sync (Phase 6). *_available: NULL = never checked, 0 = not provided
    standings_synced_at     TEXT,
    standings_stale         INTEGER NOT NULL DEFAULT 0,
    standings_available     INTEGER,
    scorers_available       INTEGER
);
CREATE INDEX IF NOT EXISTS idx_competitions_code ON competitions (competition_code);

CREATE TABLE IF NOT EXISTS teams (
    team_id          INTEGER PRIMARY KEY AUTOINCREMENT,
    external_team_id INTEGER UNIQUE,
    team_name        TEXT NOT NULL,
    short_name       TEXT,
    tla              TEXT,
    team_logo        TEXT,
    country          TEXT,
    stadium          TEXT,
    founded_year     INTEGER,
    last_updated     TEXT
);
CREATE INDEX IF NOT EXISTS idx_teams_name ON teams (team_name);

CREATE TABLE IF NOT EXISTS players (
    player_id          INTEGER PRIMARY KEY AUTOINCREMENT,
    external_player_id INTEGER UNIQUE,
    player_name        TEXT NOT NULL,
    player_photo       TEXT,
    nationality        TEXT,
    position           TEXT,
    team_id            INTEGER REFERENCES teams (team_id) ON DELETE SET NULL,
    shirt_number       INTEGER,
    espn_player_id     INTEGER              -- ESPN athlete id (separate id space)
);
CREATE INDEX IF NOT EXISTS idx_players_team ON players (team_id);

CREATE TABLE IF NOT EXISTS matches (
    match_id            INTEGER PRIMARY KEY AUTOINCREMENT,
    external_match_id   INTEGER UNIQUE,
    competition_id      INTEGER NOT NULL REFERENCES competitions (competition_id),
    home_team_id        INTEGER REFERENCES teams (team_id),
    away_team_id        INTEGER REFERENCES teams (team_id),
    kickoff_time        TEXT NOT NULL,
    match_status        TEXT NOT NULL,
    raw_status          TEXT,
    match_minute        INTEGER,
    matchday            INTEGER,
    stage               TEXT,
    home_score          INTEGER,
    away_score          INTEGER,
    home_halftime_score INTEGER,
    away_halftime_score INTEGER,
    home_penalties      INTEGER,
    away_penalties      INTEGER,
    venue               TEXT,
    referee             TEXT,
    source              TEXT NOT NULL DEFAULT 'api' CHECK (source IN ('api', 'admin')),
    last_updated        TEXT NOT NULL,
    -- match details sync (Phase 5). *_available: NULL = never checked, 0 = not provided, 1 = stored
    details_checked_at  TEXT,
    details_hash        TEXT,
    details_final       INTEGER NOT NULL DEFAULT 0,
    events_available    INTEGER,
    lineups_available   INTEGER,
    stats_available     INTEGER,
    details_source      TEXT,               -- 'football-data' or 'espn': who supplied the details
    -- ESPN supplement: linked event and refresh bookkeeping
    sup_event_id        INTEGER,
    sup_link_checked_at TEXT,
    sup_checked_at      TEXT,
    sup_final           INTEGER NOT NULL DEFAULT 0,
    sup_status          TEXT                -- linked / no_match / not_covered
);
CREATE INDEX IF NOT EXISTS idx_matches_kickoff ON matches (kickoff_time);
CREATE INDEX IF NOT EXISTS idx_matches_status ON matches (match_status);
CREATE INDEX IF NOT EXISTS idx_matches_competition ON matches (competition_id);
CREATE INDEX IF NOT EXISTS idx_matches_home ON matches (home_team_id);
CREATE INDEX IF NOT EXISTS idx_matches_away ON matches (away_team_id);

CREATE TABLE IF NOT EXISTS match_events (
    event_id          INTEGER PRIMARY KEY AUTOINCREMENT,
    match_id          INTEGER NOT NULL REFERENCES matches (match_id) ON DELETE CASCADE,
    team_id           INTEGER REFERENCES teams (team_id),
    player_id         INTEGER REFERENCES players (player_id),
    related_player_id INTEGER REFERENCES players (player_id),
    event_type        TEXT NOT NULL CHECK (event_type IN
                        ('GOAL', 'OWN_GOAL', 'PENALTY', 'MISSED_PENALTY', 'YELLOW_CARD', 'RED_CARD', 'SUBSTITUTION')),
    event_minute      INTEGER,
    additional_time   INTEGER,
    event_description TEXT
);
CREATE INDEX IF NOT EXISTS idx_events_match ON match_events (match_id);

CREATE TABLE IF NOT EXISTS match_lineups (
    lineup_id   INTEGER PRIMARY KEY AUTOINCREMENT,
    match_id    INTEGER NOT NULL REFERENCES matches (match_id) ON DELETE CASCADE,
    team_id     INTEGER NOT NULL REFERENCES teams (team_id),
    player_id   INTEGER NOT NULL REFERENCES players (player_id),
    formation   TEXT,
    position    TEXT,
    is_starting INTEGER NOT NULL DEFAULT 1,
    is_captain  INTEGER NOT NULL DEFAULT 0,
    shirt_number INTEGER,
    detail_position TEXT,               -- provider's exact role, e.g. CD-L, RB, AM-R (pitch view)
    formation_place INTEGER,            -- provider's slot number in the formation (1 = goalkeeper)
    UNIQUE (match_id, player_id)
);
CREATE INDEX IF NOT EXISTS idx_lineups_match ON match_lineups (match_id);

CREATE TABLE IF NOT EXISTS match_statistics (
    statistic_id    INTEGER PRIMARY KEY AUTOINCREMENT,
    match_id        INTEGER NOT NULL REFERENCES matches (match_id) ON DELETE CASCADE,
    team_id         INTEGER NOT NULL REFERENCES teams (team_id),
    possession      INTEGER,
    shots           INTEGER,
    shots_on_target INTEGER,
    corners         INTEGER,
    fouls           INTEGER,
    offsides        INTEGER,
    yellow_cards    INTEGER,
    red_cards       INTEGER,
    passes          INTEGER,
    pass_accuracy   INTEGER,
    extra_json      TEXT,               -- other numeric stats the provider sends (saves, free kicks, ...)
    last_updated    TEXT,
    UNIQUE (match_id, team_id)
);

-- YouTube highlight videos from official channels (found automatically or added by an admin)
CREATE TABLE IF NOT EXISTS match_highlights (
    highlight_id INTEGER PRIMARY KEY AUTOINCREMENT,
    match_id     INTEGER NOT NULL REFERENCES matches (match_id) ON DELETE CASCADE,
    video_id     TEXT NOT NULL,                 -- 11-character YouTube id; only ids are stored, never URLs
    title        TEXT,
    channel_name TEXT,
    published_at TEXT,
    source       TEXT NOT NULL DEFAULT 'auto' CHECK (source IN ('auto', 'admin')),
    sort_order   INTEGER NOT NULL DEFAULT 0,
    hidden       INTEGER NOT NULL DEFAULT 0,    -- removed by an admin; kept so the search won't add it again
    created_at   TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ', 'now')),
    UNIQUE (match_id, video_id)
);
CREATE INDEX IF NOT EXISTS idx_highlights_match ON match_highlights (match_id);

-- Minute-by-minute text commentary (from ESPN), newest sequence = latest
CREATE TABLE IF NOT EXISTS match_commentary (
    match_id  INTEGER NOT NULL REFERENCES matches (match_id) ON DELETE CASCADE,
    sequence  INTEGER NOT NULL,
    minute    TEXT,
    text      TEXT NOT NULL,
    PRIMARY KEY (match_id, sequence)
);

CREATE TABLE IF NOT EXISTS standings (
    standing_id     INTEGER PRIMARY KEY AUTOINCREMENT,
    competition_id  INTEGER NOT NULL REFERENCES competitions (competition_id) ON DELETE CASCADE,
    season          TEXT NOT NULL,
    team_id         INTEGER NOT NULL REFERENCES teams (team_id),
    played          INTEGER, won INTEGER, drawn INTEGER, lost INTEGER,
    goals_for       INTEGER, goals_against INTEGER, goal_difference INTEGER,
    points          INTEGER,
    position        INTEGER,
    stage           TEXT,
    group_name      TEXT,               -- e.g. GROUP_A for tournaments; NULL for a single league table
    form            TEXT,               -- recent results as sent by the provider, e.g. "W,D,L,W,W"
    last_updated    TEXT,
    UNIQUE (competition_id, season, team_id)
);
CREATE INDEX IF NOT EXISTS idx_standings_competition ON standings (competition_id, season);

-- Top scorers per competition season (blueprint 7.2 "TOP SCORERS" tab)
CREATE TABLE IF NOT EXISTS top_scorers (
    scorer_id      INTEGER PRIMARY KEY AUTOINCREMENT,
    competition_id INTEGER NOT NULL REFERENCES competitions (competition_id) ON DELETE CASCADE,
    season         TEXT NOT NULL,
    player_id      INTEGER NOT NULL REFERENCES players (player_id),
    team_id        INTEGER REFERENCES teams (team_id),
    rank           INTEGER,
    goals          INTEGER,
    assists        INTEGER,
    penalties      INTEGER,
    played_matches INTEGER,
    last_updated   TEXT,
    UNIQUE (competition_id, season, player_id)
);

-- Only streams from broadcasters that hold the rights. The URL never leaves the backend.
CREATE TABLE IF NOT EXISTS stream_sources (
    stream_id               INTEGER PRIMARY KEY AUTOINCREMENT,
    match_id                INTEGER NOT NULL REFERENCES matches (match_id) ON DELETE CASCADE,
    provider_name           TEXT NOT NULL,
    authorized_stream_url   TEXT NOT NULL,
    authorization_reference TEXT NOT NULL,          -- licence / agreement id with the rights holder
    stream_type             TEXT NOT NULL CHECK (stream_type IN ('HLS', 'DASH', 'EMBED')),
    language                TEXT,
    quality                 TEXT,
    availability_status     TEXT NOT NULL DEFAULT 'DISABLED'
                              CHECK (availability_status IN ('ACTIVE', 'DISABLED', 'EXPIRED', 'UNAVAILABLE')),
    region_restrictions     TEXT,                   -- JSON list of allowed ISO country codes; NULL = provider decides
    expires_at              TEXT,
    last_checked            TEXT,
    created_at              TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ', 'now')),
    content_kind            TEXT NOT NULL DEFAULT 'LIVE' CHECK (content_kind IN ('LIVE', 'REPLAY')),
    failure_count           INTEGER NOT NULL DEFAULT 0,
    last_error              TEXT
);
CREATE INDEX IF NOT EXISTS idx_streams_match ON stream_sources (match_id);

-- Runtime website settings edited by administrators (blueprint 10.5)
CREATE TABLE IF NOT EXISTS settings (
    key        TEXT PRIMARY KEY,
    value      TEXT NOT NULL,
    updated_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ', 'now'))
);

-- Every administrator action (blueprint 10.4 "LOG ADMIN ACTION", Part 13 "LOG SECURITY EVENTS")
CREATE TABLE IF NOT EXISTS admin_audit_log (
    audit_id   INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id    INTEGER REFERENCES users (user_id) ON DELETE SET NULL,
    action     TEXT NOT NULL,
    target     TEXT,
    details    TEXT,
    ip         TEXT,
    created_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ', 'now'))
);
CREATE INDEX IF NOT EXISTS idx_audit_created ON admin_audit_log (created_at);

CREATE TABLE IF NOT EXISTS announcements (
    announcement_id INTEGER PRIMARY KEY AUTOINCREMENT,
    title           TEXT NOT NULL,
    description     TEXT,
    is_active       INTEGER NOT NULL DEFAULT 1,
    start_date      TEXT,
    end_date        TEXT
);

CREATE TABLE IF NOT EXISTS api_sync_logs (
    log_id         INTEGER PRIMARY KEY AUTOINCREMENT,
    service_name   TEXT NOT NULL,
    operation      TEXT NOT NULL,
    status         TEXT NOT NULL CHECK (status IN ('success', 'error')),
    error_message  TEXT,
    execution_time REAL,
    created_at     TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ', 'now'))
);
CREATE INDEX IF NOT EXISTS idx_sync_logs_created ON api_sync_logs (created_at);
