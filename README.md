# Zaki Streams

A free-to-access football site: live scores, fixtures, results and competitions from
[football-data.org](https://www.football-data.org), and video only from broadcasters
authorised to stream a match.

Stack: **Python 3.12 + Flask**, **SQLite**, **Playwright** (headless `.m3u8` stream fetcher), and a **vanilla JavaScript** single-page frontend
(ES modules, no build step, bundled `hls.js` for browser HLS playback).

## Quick start

```powershell
python -m pip install -r requirements.txt
python -m playwright install chromium
Copy-Item .env.example .env      # then set FOOTBALL_DATA_API_KEY and SECRET_KEY in .env
python manage.py create-admin     # first administrator (asks for the password)
python run.py                     # http://127.0.0.1:5000  (Waitress; --dev for Flask's server)
```

Other commands: `python manage.py check` (configuration problems), `backup`, `sync`,
`reset-password`.

Get a free API key at <https://www.football-data.org/client/register>. Without a key the site
still runs, but shows a banner and no scores: it never makes data up.

Run the tests:

```powershell
python -m unittest discover -s tests -t .
```

## Configuration (`.env`)

| Variable | Default | Purpose |
|---|---|---|
| `FOOTBALL_DATA_API_KEY` | (empty) | football-data.org token, sent as `X-Auth-Token`. Never sent to the browser. |
| `API_RATE_LIMIT_PER_MINUTE` | `10` | Local request budget. Free tier = 10/min. |
| `LIVE_POLL_SECONDS` | `30` | Refresh interval while a match is live or about to start. |
| `IDLE_POLL_SECONDS` | `300` | Refresh interval otherwise. |
| `FIXTURE_SYNC_HOURS` | `6` | How often the fixture window is re-synced. |
| `SYNC_DAYS_BACK` / `SYNC_DAYS_AHEAD` | `2` / `7` | Fixture window around today (max 10 days in total, an API limit). |
| `MAX_LIVE_CLIENTS` | `100` | Max open live-update connections. Extra visitors fall back to polling. |
| `DETAIL_LIVE_SECONDS` | `60` | How often a live match's events/lineups/stats are re-fetched. |
| `ESPN_DETAILS` | `on` | Fill lineups, events, stats and commentary from ESPN's unofficial public API. |
| `ESPN_LIVE_SECONDS` | `60` | How often a live match that someone has open is refreshed from ESPN (min 30). |
| `YOUTUBE_HIGHLIGHTS` | `on` | Look for highlight videos of finished matches on official YouTube channels. |
| `HIGHLIGHT_COUNTRY` | `PK` | Only store highlight videos YouTube allows in this country (from the video's available-countries list). Empty = no check. |
| `DETAIL_REQUESTS_PER_RUN` | `3` | Max match-detail requests per scheduler run (protects the rate limit). |
| `STANDINGS_PER_RUN` | `2` | Max competitions whose table + scorers are fetched per run (2 requests each). |
| `STANDINGS_VERIFY_HOURS` | `12` | Re-check a table this often even when no match has finished. |
| `DATABASE_PATH` | `instance/football.db` | SQLite file. |
| `SECRET_KEY` | random | Signs admin sessions and playback links. Needs 32+ random characters; a placeholder is replaced by a random key (sessions then reset on restart). |
| `PLAYBACK_TOKEN_SECONDS` | `300` | Lifetime of a playback link. |
| `COUNTRY_HEADER` | (empty) | Header holding the visitor's country (e.g. `CF-IPCountry`). Without it, region-limited streams are refused. |
| `STREAM_CHECK_SECONDS` | `120` | Health-check interval for streams of live/imminent matches. |
| `PUBLIC_RATE_LIMIT_PER_MINUTE` | `300` | Requests per minute per visitor IP to `/api`. |
| `SESSION_HOURS` | `8` | Admin session length. |
| `TRUST_PROXY_HOPS` | `0` | Set to 1 behind one reverse proxy (real visitor IPs, HTTPS detection). |
| `COOKIE_SECURE`, `FORCE_HTTPS` | `false` | Turn on once the site is served over HTTPS (also sends HSTS). |
| `BACKUP_KEEP` | `7` | Daily database backups kept in `instance/backups` (0 = off). |
| `WEBSITE_NAME`, `HOST`, `PORT` | | Site name and bind address. |

## Project structure

```
app/
  __init__.py          app factory: config, DB check, security headers
  config.py            settings + match status list
  schema.sql, db.py    all blueprint tables (Part 2), indexes, UTC timestamps
  cache.py             in-memory TTL cache
  scheduler.py         background jobs (fixtures, live scores, cleanup)
  services/
    football_api.py    football-data.org client: rate limit, retries, error kinds
    espn.py            ESPN public API: match details, overdue results, Saudi Pro League (`KSA`) and Copa del Rey (`CDR`) schedules
    hls_fetcher.py     headless `.m3u8` stream fetcher, `808fubo30.com` auto-discovery, local HLS proxy
    sync.py            API -> database mapping, sync logs, API health state
    queries.py         read queries for the public API
  routes/
    api.py             JSON API (/api/...)
    web.py             serves the SPA for every page URL
frontend/
  index.html, css/app.css (5 colour themes; default crimson #8F0B0B and navy #03033b),
  js/ (router, components, pages/, vendor/hls.min.js)
tests/                 unittest suite (fake API client, temporary DBs)
m3u8_fetcher.py        standalone Playwright `.m3u8` sniffer CLI
run.py                 entry point
```

## Public API

| Endpoint | Notes |
|---|---|
| `GET /api/health` | DB health (503 if the database is unavailable) |
| `GET /api/status` | API connection state, last successful sync, live count |
| `GET /api/home` | live, upcoming, recent, featured competitions |
| `GET /api/matches` | `group=live\|upcoming\|results`, `from`/`to` (ISO-8601), `competition`, `team`, `order`, `limit` |
| `GET /api/matches/<id>` | one match |
| `GET /api/matches/<id>/details` | events timeline, lineups, statistics, plus `available` flags (`null` = not checked, `false` = not provided) and `details_supported` |
| `GET /api/matches/<id>/stream` | whether an authorised stream is available. Never returns the URL. |
| `GET /api/competitions[/<id>]` | competitions in the database |
| `GET /api/competitions/<id>/standings` | league table(s): one per group for tournaments |
| `GET /api/competitions/<id>/scorers` | top scorers |
| `GET /api/competitions/<id>/teams` | teams in the table, or else teams seen in its matches |
| `GET /api/search?q=` | teams, competitions, matches |
| `GET /api/matches/<id>/stream` | authorised sources this visitor may watch (never URLs) |
| `POST /api/matches/<id>/stream/token` | short-lived signed playback link |
| `POST /api/matches/<id>/fetch-m3u8` | auto-discover or headlessly fetch `.m3u8` from a stream page URL and return a local proxy URL |
| `GET /api/hls/<stream_key>/index.m3u8` | local HLS playlist proxy (rewrites segment URIs and sends captured headers) |
| `GET /api/hls/<stream_key>/seg` | local HLS segment/sub-playlist proxy |
| `GET /api/play/<token>` | re-checks access, then redirects to the broadcaster |
| `GET /api/announcements` | active site announcements |
| `/api/admin/...` | admin API: sign-in required, CSRF header on changes |
| `GET /api/live/stream` | Server-Sent Events: `hello`, `matches` (changed matches + live count), `resync`. 503 when at capacity. |

## How data flows

1. On start-up the scheduler syncs the fixture window with `GET /v4/matches?dateFrom=&dateTo=`.
2. It then polls `GET /v4/matches` (today's matches) every 30 s while anything is live
   or kicking off within 15 minutes, and every 5 minutes otherwise.
3. When a visitor picks a date outside the window, that range is fetched once on demand
   and cached for 10 minutes. If the API fails, stored data is served and the banner shows
   "may be outdated".
4. Every sync is recorded in `api_sync_logs` (kept for 14 days).
5. When a sync finds a real change (new match, score, status or minute), it is pushed straight
   to every open browser over Server-Sent Events. Pages reload just the data, and the changed
   match flashes (gold for a goal). Unchanged syncs send nothing.

### Match details (Phase 5)

Events, lineups and statistics come from `GET /v4/matches/{id}`, one request per match:

- **Which matches, when:** live matches every 60 s, matches kicking off within 75 minutes
  every 10 minutes (lineups), and each finished match once more after full time. At most 3
  requests per run, and the job never waits on the rate limit: if the budget is used up it
  stops and tries next run. Opening a match page that was never checked fetches it once.
- **Stored as:** goals (regular, penalty, own goal, with assist and running score), yellow and
  red cards (second yellow shown as red), substitutions, starting XI and bench with formation,
  shirt numbers and captain, and team statistics. Each sync replaces the match's previous
  details, so there are never duplicates. Stats the provider sends beyond the standard set
  (saves, free kicks, ...) are kept in `extra_json` and shown too.
- **Nothing is invented:** if the response leaves a section out, it's recorded as "not
  provided" and the page says so. If 5 responses in a row carry no details, or the API refuses
  the request, the platform concludes the plan doesn't include details and only re-checks hourly.
- **Live:** a new goal, card or sub found by the detail sync is pushed to open pages like a score.
- Older databases get the new columns automatically on start-up (`app/db.py` `MIGRATIONS`).

### Standings and top scorers (Phase 6)

From `GET /v4/competitions/{code}/standings` and `/scorers` (current season):

- **When:** a competition's table is marked stale the moment one of its matches finishes,
  and the scheduler (checking every minute) fetches it. Tables are also re-verified every
  12 hours. Only competitions with matches in the current sync window are fetched. At most 2
  competitions per run, never waiting on the rate limit. Opening a table that was never
  loaded fetches it once.
- **Order:** the provider's official `position` is used, because it applies each league's own
  tie-breakers (head-to-head etc.). Points, goal difference and goals scored are only a
  fallback when no position is sent.
- **Stored:** only the overall (`TOTAL`) tables; home/away splits are skipped. Tournaments keep
  one table per group. Each sync replaces the season's rows. Top scorers go in a new
  `top_scorers` table (rank, goals, assists, penalties, matches).
- **Not provided:** if a competition has no table (knock-out cup) or the plan refuses it, the
  page says so and the platform re-checks only once a day. A missing assist count is shown
  as a dash, never as 0.
- Open table pages refresh by themselves when a new table arrives (live `standings` event).

### Live updates (Phase 4)

- `app/events.py` is an in-process broker. Each browser gets a bounded queue; a browser that
  falls behind gets one `resync` event instead of a backlog.
- The stream sends a keep-alive comment every 20 s, which also detects closed connections.
- If the stream is unavailable (old browser, proxy, server at capacity), pages poll every 30 s
  (60 s on Fixtures) instead. The browser reconnects by itself after a dropped connection.
- **Scale limit:** each open stream holds one server thread. That's fine for the dev server and
  small sites. More visitors need a WSGI server with many threads or async workers, and
  multiple server processes would need a shared broker (e.g. Redis) instead of the in-process one.
  This is handled at deployment (Phase 12).
- Pushes are only as fast as the data: with the free football-data.org tier the platform syncs
  every 30 s during live matches, and the free-tier scores themselves may be delayed.

The frontend converts UTC kick-off times into the visitor's local time zone.

## External dependency: football-data.org

- **Endpoint used:** `GET https://api.football-data.org/v4/matches` (header `X-Auth-Token`).
- **Free tier:** 10 requests/minute and a limited set of competitions (including Premier League,
  La Liga, Bundesliga, Serie A, Ligue 1, Champions League, European Championship, World Cup).
  The **Europa League is not in the free tier**, so it stays empty unless the plan is upgraded.
- Free-tier scores may be delayed compared with paid plans.
- `dateFrom`/`dateTo` windows can span at most 10 days.
- Match details (`GET /v4/matches/{id}`): goals, bookings, substitutions, lineups and statistics
  are only included on plans that cover them. On plans without them, those tabs say "not
  available". Live text commentary isn't offered by football-data.org on any plan.
- `PAUSED` is shown as "Half-time" (football-data uses it for every break in play).
- Penalty shoot-outs: football-data adds shoot-out goals to `fullTime`. The platform rebuilds the
  match score from `regularTime` + `extraTime` and shows the penalties separately.

## Second source: ESPN (lineups, events, statistics, commentary)

football-data.org's free plan has no lineups, events or statistics, so those, plus minute-by-minute
text commentary, come from ESPN's public site API (`site.api.espn.com/apis/site/v2/sports/soccer`).
football-data.org stays the only source for fixtures, scores and tables, and its own details win
when a paid plan provides them (`details_source = 'football-data'`).

> **Unofficial source.** ESPN doesn't publish, document or license this API; it is the JSON feed
> behind espn.com. It needs no key, but it can change or stop without notice, and ESPN's terms of
> use don't grant permission to reuse it. It is used at the site owner's request. Switch it off
> with `ESPN_DETAILS=off`. No access controls are worked around: plain GET requests, at most
> 30 a minute, and only for matches someone has open.

- **Competitions:** PL, ELC, PD, BL1, SA, FL1, DED, PPL, BSA, CL, EC, WC (football-data code ->
  ESPN league slug in `app/services/espn.py`, `LEAGUES`). Other competitions show "not covered".
- **Linking:** `GET /{league}/scoreboard?dates=YYYYMMDD` (cached 1 h; the previous day is checked
  too because ESPN's dates follow US time) links our matches by kick-off time (±30 min) and both
  team names. If no event clearly fits, or two fit about equally well, the match is left unlinked.
- **Details:** `GET /{league}/summary?event=N` returns rosters, key events, box score and
  commentary in one request: every 10 min in the 75 min before kick-off (lineups), every
  `ESPN_LIVE_SECONDS` (default 60) while live, and after full time until ESPN marks it complete.
- **Commentary:** stored in `match_commentary` exactly as ESPN wrote it, shown newest first.
- **Not stored:** VAR checks, delays, penalty shoot-out kicks, decimal stats such as shot %.
  Pass accuracy is worked out from accurate/total passes. A stat ESPN doesn't send shows as "-".
- **Substitutions:** ESPN lists the player coming on first ("X replaces Y").
- **Pitch view (Lineups tab):** both starting XIs on one pitch, home at the bottom, away at the top,
  placed from the formation string and each player's ESPN role (`CD-L`, `RB`, `AM-R` ...; stored in
  `match_lineups.detail_position`). Goals, own goals, cards, captain and substitution minutes are
  marked on the players from the events timeline. If a team can't be placed (no roles, no single
  keeper), the tab falls back to plain lists. Layout code: `frontend/js/pages/pitch.js`.
- The match page credits the source under the details ("Match details: ESPN").
- API-Football was tried first and replaced; its leftover database columns (`af_*`) are unused.
- **Stale results from football-data.org:** its server caches each date range separately and can
  keep answering with a pre-match copy of games that have finished (seen: 32 hours old). So:
  - a match is only updated from a copy whose `lastUpdated` is at least as new as the one stored
    (`matches.api_updated_at`), and a finished match never goes back to "not started" from an
    older or undated copy;
  - every 10 minutes, matches still "not started" 2.5 h after kick-off (last 3 days) get their final
    score from ESPN once ESPN marks them complete. A newer football-data.org copy still wins.

## Highlights (YouTube)

Finished matches show highlight videos from official channels at the top of the Overview tab.

- **Where they come from:** the public RSS feeds (no key) of leagues and rights-holding
  broadcasters: Serie A, LALIGA, Bundesliga, Ligue 1, Premier League, FIFA, NBC Sports,
  Sky Sports Football and CBS Sports Golazo. The list and which competitions use which channel
  are at the top of `app/services/highlights.py`.
- **When:** every 15 minutes for matches that finished in the last 3 days, and straight away
  when someone opens a finished match. Feeds are cached for 15 minutes.
- **Matching:** the video must come from a channel listed for that competition, be published
  after kick-off, name both teams (full name, distinctive word or a common nickname like
  "Spurs"), and say it's highlights. If the title shows a score it must be this match's score.
  The league's own channel may leave out the word "highlights" but then must show the right score.
- **Limits:** a feed only lists a channel's 15 latest uploads, so a video is caught only if the
  search runs before 15 newer uploads push it out (the 15-minute schedule does this while the
  server runs). The Eredivisie and Liga Portugal have no channel with a feed, so their matches
  depend on Sky/CBS or an admin.
- **Playing:** YouTube's own privacy-mode player (`youtube-nocookie.com`), loaded only when the
  visitor presses play. The uploader's embedding and country rules apply; some videos say
  "not available in your country", and the page suggests trying another video.
- **Admin → Highlights:** see all videos, remove a wrong one (it stays hidden; the search won't
  add it back), add an official video by link, or run the search now. All logged in the audit log.
- Turn the automatic search off with `YOUTUBE_HIGHLIGHTS=off`.

## Video streaming (Phase 7)

Only broadcaster-authorised streams are ever played. An admin adds a stream with the
broadcaster's name, the licence or agreement reference and the official URL, and has to tick a
box confirming the authorisation. Types: HLS, DASH, or `EMBED` (the broadcaster's own player).
Content kind: live (shown while the match is live) or replay (shown after it ends).

- The URL never reaches the page. The player asks `POST /api/matches/<id>/stream/token` for a
  signed link valid for 5 minutes; `GET /api/play/<token>` checks the link, the stream's status,
  expiry and region again, then redirects to the broadcaster.
- **Regions:** if a stream is limited to some countries, visitors from elsewhere, or whose
  country is unknown, are refused with "not available in your region". Nothing is bypassed.
- **Fallback:** if a source fails while playing, the next authorised source starts by itself.
  Visitors can also switch source, quality or language.
- **Health checks:** every 2 minutes the server tests the streams of live and imminent matches,
  marks failing ones unavailable and re-enables them when they recover. Expired rights are
  switched off. Only the origins of active streams are allowed in the Content-Security-Policy.
- **Browser support:** HLS plays natively in Safari, Edge and current Chrome; DASH needs a browser
  with native support. Otherwise the page says the format isn't supported. Adding hls.js/dash.js
  would widen support but means bundling a third-party library.

## Admin area (Phase 8)

`/admin` (link in the footer). Create the first administrator with `python manage.py create-admin`.

- **Dashboard:** live/today counts, API connection, request budget, sync log, manual sync
  buttons, database backup.
- **Streams:** add/edit/test/enable/disable/delete authorised streams.
- **Competitions:** hide or show competitions on the public site.
- **Announcements:** site-wide banners with optional start and end times.
- **Settings** (admins): site name, featured competitions, default theme.
- **Users** (admins): add editors or admins, disable accounts, set passwords.
- **Audit log** (admins): every sign-in, failed sign-in and change, with IP.

Roles: *editor* manages streams, announcements, competitions and syncs. *admin* can do
everything. Admins can't remove their own admin access.

## Security (Phase 10)

- Passwords hashed with scrypt; 12+ characters. Unknown usernames take the same time to check.
- 5 failed sign-ins lock the IP and the username for 15 minutes.
- Session cookie: HttpOnly, SameSite=Strict, Secure when `COOKIE_SECURE=true`. Disabling a user or
  changing a password ends their sessions at once.
- Every admin change needs a CSRF token (`X-CSRF-Token` header matched against the session).
- Public API limited to 300 requests/minute per IP; request bodies capped at 64 KB.
- Headers: strict CSP (scripts and styles from this site only), `X-Frame-Options: DENY`,
  `nosniff`, `Referrer-Policy`, `Permissions-Policy`, HSTS on HTTPS.
- Stream URLs must be public `https://` hosts (no internal addresses, no embedded credentials),
  also checked on redirects during health checks.
- The API key and stream URLs are never sent to visitors.

## Streaming policy

Only sources from broadcasters that hold the rights for a match are stored (`stream_sources`
requires an `authorization_reference`). Stream URLs never leave the backend. The site never
bypasses broadcaster authentication or regional restrictions.

## Milestones

| Phase | Status |
|---|---|
| 1 Project setup | Done: Flask + SQLite + frontend wired; full schema created |
| 2 UI | Done: navigation, home, live, fixtures, results, competitions, match page, search, 5 themes (default: Zaki Streams crimson & navy), responsive |
| 3 Football API | Done: `/v4/matches` sync, rate limiting, retries, cache fallback |
| 4 Live scores | Done: adaptive API polling, change detection, SSE push to browsers, polling fallback |
| 5 Match details | Done: events timeline, lineups, statistics from `/v4/matches/{id}`, filled from ESPN (plus text commentary) when the football-data plan lacks them |
| 6 Competition system | Done: league tables, top scorers, teams, competition overview; refreshed after finished matches |
| 7 Video player | Done: authorised sources only, signed short-lived playback links, region checks, automatic fallback |
| 8 Admin | Done: sign-in, dashboard, streams, highlights, competitions, announcements, settings, users, audit log |
| 9 Automation | Done: stream health checks, rights expiry, daily backups, manual sync from the dashboard |
| 10 Security | Done: hashing, lockout, CSRF, rate limits, headers, SSRF-safe stream URLs |
| 11 Testing | Done: 118 automated tests; pages checked in a browser on desktop and mobile |
| 12 Deployment | Done: Waitress server, Dockerfile, systemd unit, Caddy HTTPS config |

## Deployment (Phase 12)

Run **one** process: the scheduler and live updates live inside it. `python run.py` starts
Waitress with a thread per possible live connection (`MAX_LIVE_CLIENTS` + 16).

**Docker:**

```powershell
docker build -t football-platform .
docker run -d --name football -p 8000:8000 --env-file .env -v football-data:/data football-platform
docker exec -it football python manage.py create-admin
```

**Linux server:** copy the project to `/opt/football-platform`, `pip install -r requirements.txt`,
create `.env`, then install `deploy/football-platform.service` (systemd).

**HTTPS:** put a reverse proxy in front. `deploy/Caddyfile` gets a certificate automatically and
doesn't buffer live updates. Then set `TRUST_PROXY_HOPS=1`, `COOKIE_SECURE=true`,
`FORCE_HTTPS=true`. On Cloudflare also set `COUNTRY_HEADER=CF-IPCountry`.

Before going live: `python manage.py check`.