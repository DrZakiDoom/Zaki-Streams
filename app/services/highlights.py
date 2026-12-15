"""YouTube highlights from official channels (leagues and rights-holding broadcasters).

Videos are found through each channel's public RSS feed (no key, no scraping):
    https://www.youtube.com/feeds/videos.xml?channel_id=UC...
A feed lists the channel's 15 latest uploads, so finished matches are checked every
15 minutes for 3 days, and a found video is stored for good.

A video is linked to a match only when all of these hold:
  * it comes from a channel listed for that match's competition;
  * it was published after kick-off and within 3 days;
  * the title says it's a highlights video (highlights / resumen / résumé ...);
  * both team names appear in the title;
  * if the title shows a score, it is the match's score;
  * YouTube allows the video in HIGHLIGHT_COUNTRY (default PK), going by the
    available-countries list on the video's watch page.
Embedding is done by YouTube's own player (youtube-nocookie.com), so the uploader's
embedding and country settings always apply; we never work around them.
"""
from __future__ import annotations

import logging
import re
import threading
import time
import unicodedata
import urllib.error
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET
from datetime import datetime, timedelta, timezone

from ..db import connect, to_utc_string, utc_now

log = logging.getLogger(__name__)

FEED_URL = "https://www.youtube.com/feeds/videos.xml?channel_id={}"
WATCH_URL = "https://www.youtube.com/watch?v={}&hl=en"
AVAILABLE_RE = re.compile(r'"availableCountries":\[([^\]]*)\]')
PLAYABILITY_RE = re.compile(r'"playabilityStatus":\{"status":"([A-Z_]+)"')


def available_countries(html: str) -> set[str] | None:
    """Countries YouTube lists for a video on its watch page; None if the page has no list."""
    m = AVAILABLE_RE.search(html)
    if not m:
        return None
    return set(re.findall(r'"([A-Z]{2})"', m.group(1)))
NS = {"a": "http://www.w3.org/2005/Atom", "yt": "http://www.youtube.com/xml/schemas/2015"}

# Official channels, checked 2026-12-15 (handle -> channel id). Order = preference when several match.
CHANNELS = {
    "seriea": ("Serie A", "UCBJeMCIeLQos7wacox4hmLQ"),
    "laliga": ("LALIGA EA SPORTS", "UCTv-XvfzLX3i4IGWAm4sbmA"),
    "bundesliga": ("Bundesliga", "UC6UL29enLNe4mqwTfAyeNuw"),
    "ligue1": ("Ligue 1 McDonald's", "UCQsH5XtIc9hONE1BQjucM0g"),
    "premierleague": ("Premier League", "UCG5qGWdu8nIRZqJ_GgDwQ-w"),
    "fifa": ("FIFA", "UCpcTrCXblq78GZrTUTLWeBw"),
    "nbcsports": ("NBC Sports", "UCqZQlzSHbVJrwrn5XvzrzcA"),
    "skysports": ("Sky Sports Football", "UCZ7wY7MRDSygp63HIEfdQZA"),
    "cbsgolazo": ("CBS Sports Golazo", "UCET00YnetHT7tOpu12v8jxg"),
}
# football-data.org competition code -> channels to look in
COMPETITION_CHANNELS = {
    "PL": ["premierleague", "nbcsports", "skysports"],
    "ELC": ["skysports"],
    "PD": ["laliga", "skysports", "cbsgolazo"],
    "BL1": ["bundesliga", "skysports", "cbsgolazo"],
    "SA": ["seriea", "cbsgolazo", "skysports"],
    "FL1": ["ligue1", "skysports", "cbsgolazo"],
    "DED": ["skysports", "cbsgolazo"],
    "PPL": ["skysports", "cbsgolazo"],
    "CL": ["cbsgolazo", "skysports"],
    "CDR": ["cbsgolazo", "skysports"],
    "EL": ["cbsgolazo", "skysports"],
    "EC": ["skysports", "cbsgolazo"],
    "WC": ["fifa", "skysports"],
}
LEAGUE_CHANNELS = {"seriea", "laliga", "bundesliga", "ligue1", "premierleague", "fifa"}  # the competitions' own
KEYWORDS = ("highlight", "resumen", "resume", "extended", "sintesi", "melhores momentos", "samenvatting")
VIDEO_ID = re.compile(r"^[A-Za-z0-9_-]{11}$")
# words too common in club names to identify a team on their own
COMMON = {"fc", "cf", "afc", "sc", "ac", "as", "ss", "ssc", "us", "cd", "ud", "sd", "rc", "rcd", "fk", "sk", "sv",
          "club", "de", "da", "do", "del", "la", "le", "calcio", "football", "futbol", "cp", "city", "united",
          "real", "sporting", "athletic", "atletico", "olympique", "1", "04", "05", "1899", "1909", "1846",
          "vfb", "vfl", "tsg", "bv", "borussia", "hotspur", "albion", "wanderers", "town", "county", "rovers"}


def normalize(text: str | None) -> list[str]:
    text = unicodedata.normalize("NFKD", text or "").encode("ascii", "ignore").decode().lower()
    return [t for t in re.split(r"[^a-z0-9]+", text) if t]


def _contains(tokens: list[str], phrase: list[str]) -> bool:
    n = len(phrase)
    return n > 0 and any(tokens[i:i + n] == phrase for i in range(len(tokens) - n + 1))


# nicknames broadcasters use in titles (distinctive word of the full name -> nickname)
ALIASES = {"tottenham": ["spurs"], "wolverhampton": ["wolves"], "manchester united": ["man utd", "man united"],
           "manchester city": ["man city"], "paris saint germain": ["psg"], "internazionale": ["inter"],
           "monchengladbach": ["gladbach"], "barcelona": ["barca"], "nottingham": ["forest"],
           "athletic club": ["athletic bilbao"]}


def team_in_title(title_tokens: list[str], names: list[str | None]) -> bool:
    """The team's short or full name appears, a distinctive word of it (Bremen, Leverkusen ...) or a nickname."""
    full = " ".join(normalize(" ".join(n for n in names if n)))
    for key, nicknames in ALIASES.items():
        if key in full and any(_contains(title_tokens, nick.split()) for nick in nicknames):
            return True
    for name in names:
        tokens = normalize(name)
        core = [t for t in tokens if t not in COMMON]
        if core and _contains(title_tokens, core):
            return True
        if tokens and _contains(title_tokens, tokens):
            return True
        if any(len(t) >= 5 and t in title_tokens for t in core):
            return True
    return False


SCORE_RE = re.compile(r"(?<!\d)(\d{1,2})\s*[-–:]\s*(\d{1,2})(?!\d)")


def title_matches(title: str, match, league_channel: bool = False) -> bool:
    """league_channel: the competition's own channel, whose match videos (e.g. Ligue 1's
    "LYON - MARSEILLE (1-2) | Week 14") may not say "highlights"; those need the right score."""
    plain = unicodedata.normalize("NFKD", title.lower()).encode("ascii", "ignore").decode()
    has_keyword = any(k in plain for k in KEYWORDS)
    if not has_keyword and not league_channel:
        return False
    tokens = normalize(title)
    if not team_in_title(tokens, [match["home_name"], match["home_short"]]):
        return False
    if not team_in_title(tokens, [match["away_name"], match["away_short"]]):
        return False
    hs, as_ = match["home_score"], match["away_score"]
    if hs is None or as_ is None:
        return has_keyword
    scores = [(int(a), int(b)) for a, b in SCORE_RE.findall(title) if int(a) <= 20 and int(b) <= 20]
    right = any(s in ((hs, as_), (as_, hs)) for s in scores)
    if not has_keyword:
        return right
    # a title that shows a score must show this match's score (else it's another meeting of these teams)
    return not scores or right


def parse_feed(xml_text: str) -> list[dict]:
    root = ET.fromstring(xml_text)
    out = []
    for e in root.findall("a:entry", NS):
        vid = (e.findtext("yt:videoId", default="", namespaces=NS) or "").strip()
        title = (e.findtext("a:title", default="", namespaces=NS) or "").strip()
        published = (e.findtext("a:published", default="", namespaces=NS) or "").strip()
        if VIDEO_ID.match(vid) and title:
            out.append({"video_id": vid, "title": title[:300], "published": published})
    return out


def _parse_time(value):
    try:
        dt = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except ValueError:
        return None
    return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)


def youtube_id(url_or_id: str) -> str | None:
    """Video id from a YouTube link (watch, youtu.be, shorts, embed) or a bare id. None if not YouTube."""
    value = (url_or_id or "").strip()
    if VIDEO_ID.match(value):
        return value
    try:
        u = urllib.parse.urlparse(value)
    except ValueError:
        return None
    host = (u.hostname or "").lower()
    if u.scheme not in ("http", "https"):
        return None
    if host == "youtu.be":
        candidate = u.path.lstrip("/").split("/")[0]
    elif host in ("youtube.com", "www.youtube.com", "m.youtube.com", "music.youtube.com", "www.youtube-nocookie.com"):
        if u.path == "/watch":
            candidate = (urllib.parse.parse_qs(u.query).get("v") or [""])[0]
        else:
            m = re.match(r"^/(?:shorts|embed|live|v)/([^/?#]+)", u.path)
            candidate = m.group(1) if m else ""
    else:
        return None
    return candidate if VIDEO_ID.match(candidate) else None


class HighlightService:
    FEED_TTL = 900
    WINDOW = timedelta(days=3)

    def __init__(self, config, cache, sync=None, opener=None):
        self.config = config
        self.cache = cache
        self.sync = sync
        self._opener = opener or urllib.request.urlopen
        self._lock = threading.Lock()
        self.state = {"last_run": None, "last_error": None, "found_total": 0}

    @property
    def enabled(self) -> bool:
        return self.config.highlights_enabled

    def feed(self, key: str) -> list[dict]:
        cache_key = f"yt:feed:{key}"
        cached = self.cache.get(cache_key)
        if cached is not None:
            return cached
        _, channel_id = CHANNELS[key]
        req = urllib.request.Request(FEED_URL.format(channel_id),
                                     headers={"User-Agent": "football-platform/0.1", "Accept": "application/atom+xml"})
        try:
            with self._opener(req, timeout=15) as resp:
                entries = parse_feed(resp.read().decode("utf-8", "replace"))
        except (urllib.error.URLError, TimeoutError, OSError, ET.ParseError) as exc:
            self.state["last_error"] = f"{CHANNELS[key][0]}: {exc}"[:200]
            log.warning("YouTube feed %s failed: %s", key, exc)
            self.cache.set(cache_key, [], 300)  # try again in 5 minutes
            return []
        self.cache.set(cache_key, entries, self.FEED_TTL)
        return entries

    def available_in_region(self, video_id: str) -> bool | None:
        """Whether YouTube allows the video in config.highlight_country.
        True/False from the video's available-countries list (or, without one, whether it plays);
        None when the page can't be fetched, so the video is checked again next run."""
        country = (getattr(self.config, "highlight_country", "") or "").upper()
        if not country:
            return True
        cache_key = f"yt:region:{country}:{video_id}"
        cached = self.cache.get(cache_key)
        if cached is not None:
            return cached
        req = urllib.request.Request(WATCH_URL.format(video_id),
                                     headers={"User-Agent": "Mozilla/5.0", "Accept-Language": "en"})
        try:
            with self._opener(req, timeout=15) as resp:
                html = resp.read().decode("utf-8", "replace")
        except (urllib.error.URLError, TimeoutError, OSError) as exc:
            log.warning("YouTube region check for %s failed: %s", video_id, exc)
            return None
        countries = available_countries(html)
        if countries is not None:
            allowed = country in countries
        else:
            status = PLAYABILITY_RE.search(html)
            if not status:
                return None  # not a page we understand: try again later
            allowed = status.group(1) == "OK"
        self.cache.set(cache_key, allowed, 86400)
        if not allowed:
            log.info("Skipping highlight %s: not available in %s", video_id, country)
        return allowed

    def _candidates(self, conn, match_id: int | None = None):
        sql = """SELECT m.match_id, m.kickoff_time, m.home_score, m.away_score, c.competition_code,
                        h.team_name AS home_name, h.short_name AS home_short,
                        a.team_name AS away_name, a.short_name AS away_short
                 FROM matches m JOIN competitions c ON c.competition_id = m.competition_id
                 JOIN teams h ON h.team_id = m.home_team_id JOIN teams a ON a.team_id = m.away_team_id
                 WHERE m.match_status = 'COMPLETED' AND m.kickoff_time >= ?"""
        params = [to_utc_string(datetime.now(timezone.utc) - self.WINDOW)]
        if match_id is not None:
            sql += " AND m.match_id = ?"
            params.append(match_id)
        else:  # matches that already have one are done
            sql += " AND NOT EXISTS (SELECT 1 FROM match_highlights x WHERE x.match_id = m.match_id AND x.hidden = 0)"
        return conn.execute(sql, params).fetchall()

    def find(self, match_id: int | None = None) -> int:
        """Look for highlights of recently finished matches (or one match). Returns videos stored."""
        if not self.enabled:
            return 0
        if not self._lock.acquire(blocking=False):
            return 0
        try:
            conn = connect(self.config.database_path)
            try:
                found = self._find(conn, match_id)
            finally:
                conn.close()
        finally:
            self._lock.release()
        self.state["last_run"] = utc_now()
        self.state["found_total"] += found
        if found:
            self.cache.invalidate_prefix("api:")
        return found

    def _find(self, conn, match_id) -> int:
        stored = 0
        for m in self._candidates(conn, match_id):
            kickoff = _parse_time(m["kickoff_time"])
            for rank, key in enumerate(COMPETITION_CHANNELS.get((m["competition_code"] or "").upper(), [])):
                for v in self.feed(key):
                    published = _parse_time(v["published"])
                    if published is None or not (kickoff < published < kickoff + self.WINDOW):
                        continue
                    if not title_matches(v["title"], m, league_channel=key in LEAGUE_CHANNELS):
                        continue
                    if not self.available_in_region(v["video_id"]):
                        continue
                    cur = conn.execute(
                        """INSERT OR IGNORE INTO match_highlights
                               (match_id, video_id, title, channel_name, published_at, source, sort_order)
                           VALUES (?, ?, ?, ?, ?, 'auto', ?)""",
                        (m["match_id"], v["video_id"], v["title"], CHANNELS[key][0],
                         to_utc_string(published), rank))
                    stored += cur.rowcount
        conn.commit()
        return stored

    def status(self) -> dict:
        return {"enabled": self.enabled, "channels": len(CHANNELS), **self.state}

    def on_view(self, match: dict) -> None:
        """A finished match was opened: check its channels now (feeds are cached for 15 min)."""
        if self.enabled and match.get("match_status") == "COMPLETED":
            try:
                self.find(match["match_id"])
            except Exception:
                log.exception("Highlight lookup failed for match %s", match.get("match_id"))


def list_for_match(conn, match_id: int) -> list[dict]:
    rows = conn.execute(
        """SELECT highlight_id, video_id, title, channel_name, published_at, source FROM match_highlights
           WHERE match_id = ? AND hidden = 0 ORDER BY source = 'admin' DESC, sort_order, published_at""", (match_id,)).fetchall()
    return [{"id": r["highlight_id"], "video_id": r["video_id"], "title": r["title"], "channel": r["channel_name"],
             "published_at": r["published_at"], "source": r["source"],
             "url": f"https://www.youtube.com/watch?v={r['video_id']}",
             "thumbnail": f"https://i.ytimg.com/vi/{r['video_id']}/hqdefault.jpg"} for r in rows]
