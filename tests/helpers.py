"""Test helpers. The payload below is TEST DATA shaped like football-data.org v4
/matches responses; team names are fictional and it is never shown on the site."""
from __future__ import annotations

import copy
import os
import tempfile
from datetime import datetime, timedelta, timezone

from app import create_app
from app.config import Config
from app.services.football_api import ApiError


def iso(dt: datetime) -> str:
    return dt.strftime("%Y-%m-%dT%H:%M:%SZ")


def _team(tid, name):
    return {"id": tid, "name": f"{name} FC", "shortName": name, "tla": name[:3].upper(),
            "crest": f"https://crests.example.test/{tid}.png"}


COMP = {"id": 9001, "name": "Test League", "code": "TL", "type": "LEAGUE", "emblem": "https://crests.example.test/tl.png"}
AREA = {"id": 1, "name": "Testland", "code": "TST"}
SEASON = {"id": 1, "startDate": "2026-08-01", "endDate": "2027-05-30", "currentMatchday": 15}


def make_match(mid, status, kickoff, home=(1, "Alpha"), away=(2, "Beta"), ft=(None, None), ht=(None, None), **extra):
    m = {
        "area": AREA, "competition": COMP, "season": SEASON,
        "id": mid, "utcDate": iso(kickoff), "status": status, "matchday": 15, "stage": "REGULAR_SEASON",
        "lastUpdated": iso(datetime.now(timezone.utc)),
        "homeTeam": _team(*home) if home else {"id": None, "name": None},
        "awayTeam": _team(*away) if away else {"id": None, "name": None},
        "score": {"winner": None, "duration": "REGULAR",
                  "fullTime": {"home": ft[0], "away": ft[1]}, "halfTime": {"home": ht[0], "away": ht[1]}},
        "referees": [{"id": 5, "name": "Ref Example", "type": "REFEREE", "nationality": "Testland"}],
    }
    m.update(extra)
    return m


def sample_payload(now: datetime | None = None) -> dict:
    now = now or datetime.now(timezone.utc)
    return {
        "filters": {}, "resultSet": {"count": 4},
        "matches": [
            make_match(101, "IN_PLAY", now - timedelta(minutes=40), (1, "Alpha"), (2, "Beta"), ft=(1, 0), ht=(1, 0)),
            make_match(102, "TIMED", now + timedelta(hours=3), (3, "Gamma"), (4, "Delta")),
            make_match(103, "FINISHED", now - timedelta(days=1), (2, "Beta"), (3, "Gamma"), ft=(2, 2), ht=(0, 1)),
            make_match(104, "SCHEDULED", now + timedelta(days=2), None, None),  # undecided teams
        ],
    }


def _person(pid, name, position=None, shirt=None):
    p = {"id": pid, "name": name}
    if position:
        p.update(position=position, shirtNumber=shirt)
    return p


def detail_payload(base: dict) -> dict:
    """TEST DATA: a /v4/matches/{id} response with every detail section, for match 101."""
    m = copy.deepcopy(base)
    home, away = m["homeTeam"], m["awayTeam"]
    home.update(formation="4-3-3", captain={"id": 1001},
                lineup=[_person(1000, "Home Keeper", "Goalkeeper", 1), _person(1001, "Home Defender", "Defence", 4),
                        _person(1002, "Home Striker", "Offence", 9)],
                bench=[_person(1003, "Home Sub", "Midfield", 14)],
                statistics={"ball_possession": 58, "shots": 9, "shots_on_goal": 4, "corner_kicks": 5,
                            "fouls": 7, "offsides": 1, "yellow_cards": 1, "red_cards": 0, "saves": 2})
    away.update(formation="4-4-2",
                lineup=[_person(2000, "Away Keeper", "Goalkeeper", 1), _person(2001, "Away Winger", "Midfield", 7)],
                bench=[_person(2002, "Away Sub", "Offence", 18)],
                statistics={"ball_possession": "42%", "shots": 3, "shots_on_goal": 1, "corner_kicks": 2,
                            "fouls": 11, "offsides": 3, "yellow_cards": 2, "red_cards": 0, "saves": 3})
    m["venue"] = "Test Arena"
    m["goals"] = [{"minute": 23, "injuryTime": None, "type": "REGULAR", "team": {"id": home["id"]},
                   "scorer": {"id": 1002, "name": "Home Striker"}, "assist": {"id": 1001, "name": "Home Defender"},
                   "score": {"home": 1, "away": 0}}]
    m["bookings"] = [{"minute": 45, "injuryTime": 2, "team": {"id": away["id"]},
                      "player": {"id": 2001, "name": "Away Winger"}, "card": "YELLOW"},
                     {"minute": 60, "team": {"id": away["id"]},
                      "player": {"id": 2001, "name": "Away Winger"}, "card": "YELLOW_RED"}]
    m["substitutions"] = [{"minute": 61, "team": {"id": away["id"]},
                           "playerOut": {"id": 2000, "name": "Away Keeper"},
                           "playerIn": {"id": 2002, "name": "Away Sub"}}]
    return m


def _row(pos, tid, name, played, w, d, l, gf, ga, pts, form=None):
    return {"position": pos, "team": _team(tid, name), "playedGames": played, "form": form, "won": w,
            "draw": d, "lost": l, "points": pts, "goalsFor": gf, "goalsAgainst": ga, "goalDifference": gf - ga}


def standings_payload(points_alpha=31) -> dict:
    """TEST DATA: /v4/competitions/TL/standings with TOTAL, HOME and AWAY tables."""
    total = [_row(1, 1, "Alpha", 15, 10, 1, 4, 30, 15, points_alpha, "W,W,D,L,W"),
             _row(2, 3, "Gamma", 15, 9, 2, 4, 25, 18, 29, "L,W,W,W,D"),
             _row(3, 2, "Beta", 15, 6, 3, 6, 20, 20, 21),
             _row(4, 4, "Delta", 15, 1, 2, 12, 8, 30, 5)]
    return {"competition": COMP, "season": SEASON, "standings": [
        {"stage": "REGULAR_SEASON", "type": "TOTAL", "group": None, "table": total},
        {"stage": "REGULAR_SEASON", "type": "HOME", "group": None, "table": total[:2]},
    ]}


def scorers_payload() -> dict:
    return {"competition": COMP, "season": SEASON, "scorers": [
        {"player": {"id": 1002, "name": "Home Striker", "nationality": "Testland", "section": "Offence"},
         "team": _team(1, "Alpha"), "playedMatches": 15, "goals": 14, "assists": 3, "penalties": 2},
        {"player": {"id": 3001, "name": "Gamma Forward", "nationality": "Elsewhere"},
         "team": _team(3, "Gamma"), "playedMatches": 14, "goals": 11, "assists": None, "penalties": 0},
    ]}


class FakeClient:
    """Stands in for FootballDataClient."""

    def __init__(self, payload=None, error: ApiError | None = None, configured=True, details=None,
                 standings=None, scorers=None):
        self.payload = payload
        self.error = error
        self.configured = configured
        self.details = details or {}  # external id -> /matches/{id} response (or ApiError)
        self.standings = standings or {}  # competition code -> response (or ApiError)
        self.scorers = scorers or {}
        self.calls = []
        self.detail_calls = []
        self.table_calls = []

    def _competition(self, store, kind, code):
        self.table_calls.append((kind, code))
        result = store.get(code)
        if isinstance(result, ApiError):
            raise result
        if result is None:
            raise ApiError("CLIENT_ERROR", "not found", 404)
        return copy.deepcopy(result)

    def get_standings(self, code, wait=False):
        return self._competition(self.standings, "standings", code)

    def get_scorers(self, code, limit=20, wait=False):
        return self._competition(self.scorers, "scorers", code)

    def get_matches(self, date_from=None, date_to=None, retry=True, wait=True):
        self.calls.append((date_from, date_to))
        if self.error:
            raise self.error
        return copy.deepcopy(self.payload)

    def get_match(self, external_id, wait=False):
        self.detail_calls.append(external_id)
        result = self.details.get(external_id)
        if isinstance(result, ApiError):
            raise result
        if result is None:  # plan without details: core match fields only
            base = next(m for m in self.payload["matches"] if m["id"] == external_id)
            return copy.deepcopy(base)
        return copy.deepcopy(result)


class FakeEspnClient:
    """Stands in for EspnClient (no network). TEST DATA only."""

    def __init__(self, scoreboards=None, summaries=None, error: ApiError | None = None, enabled=True):
        self.scoreboards = scoreboards or {}  # (league, iso date) -> list of events
        self.summaries = summaries or {}      # event id -> summary
        self.error = error
        self.enabled = enabled
        self.calls = []

    @property
    def configured(self):
        return self.enabled

    def requests_last_minute(self):
        return len(self.calls)

    def _result(self, value):
        if self.error:
            raise self.error
        return copy.deepcopy(value)

    def scoreboard(self, league, day):
        self.calls.append(("scoreboard", league, day.isoformat()))
        return self._result(self.scoreboards.get((league, day.isoformat()), []))

    def summary(self, league, event_id):
        self.calls.append(("summary", league, event_id))
        if event_id not in self.summaries and not self.error:
            raise ApiError("CLIENT_ERROR", "HTTP 404", 404)
        return self._result(self.summaries.get(event_id))


def espn_event(eid, kickoff: datetime, home, away) -> dict:
    """TEST DATA shaped like an ESPN scoreboard event (fictional teams)."""
    return {"id": str(eid), "date": kickoff.strftime("%Y-%m-%dT%H:%MZ"), "competitions": [{"competitors": [
        {"homeAway": "home", "team": {"id": str(home[0]), "displayName": home[1], "shortDisplayName": home[1]}},
        {"homeAway": "away", "team": {"id": str(away[0]), "displayName": away[1], "shortDisplayName": away[1]}}]}]}


def espn_summary(eid, home=(70, "Alpha"), away=(71, "Beta"), state="in") -> dict:
    """TEST DATA shaped like an ESPN /summary response (fictional teams and players)."""
    hid, aid = str(home[0]), str(away[0])

    def player(pid, name, jersey, pos, starter):
        return {"starter": starter, "jersey": str(jersey), "position": {"abbreviation": pos},
                "athlete": {"id": str(pid), "displayName": name}}

    def ev(kind, text, clock, team, *people, shootout=False):
        return {"type": {"type": kind, "text": kind}, "text": text, "clock": {"displayValue": clock},
                "team": {"id": team}, "participants": [{"athlete": {"id": str(p[0]), "displayName": p[1]}} for p in people],
                "shootout": shootout}

    nine, back, mid, bench = (5002, "Es Home Nine"), (5001, "Es Home Back"), (6001, "Es Away Mid"), (6002, "Es Away Bench")
    return {
        "header": {"id": str(eid), "competitions": [{
            "status": {"type": {"state": state, "completed": state == "post"}},
            "competitors": [{"homeAway": "home", "team": {"id": hid}}, {"homeAway": "away", "team": {"id": aid}}]}]},
        "rosters": [
            {"homeAway": "home", "team": {"id": hid}, "formation": "4-3-3", "roster": [
                player(5000, "Es Home Keeper", 1, "G", True), player(5001, "Es Home Back", 5, "CD-L", True),
                player(5002, "Es Home Nine", 9, "F", True), player(5003, "Es Home Bench", 12, "SUB", False)]},
            {"homeAway": "away", "team": {"id": aid}, "formation": "3-5-2", "roster": [
                player(6000, "Es Away Keeper", 1, "G", True), player(6001, "Es Away Mid", 8, "AM-R", True),
                player(6002, "Es Away Bench", 17, "SUB", False)]},
        ],
        "keyEvents": [
            {"type": {"type": "kickoff"}, "text": "First Half begins.", "clock": {"displayValue": ""}},
            ev("goal---header", "Goal! Alpha 1, Beta 0.", "12'", hid, nine, back),
            ev("yellow-card", "Es Away Mid is shown the yellow card.", "45'+1'", aid, mid),
            ev("substitution", "Substitution, Beta. Es Away Bench replaces Es Away Mid.", "58'", aid, bench, mid),
            ev("penalty---scored", "Goal! Alpha 2, Beta 0.", "70'", hid, nine),
            ev("penalty---scored", "Shoot-out kick", "120'", hid, back, shootout=True),
        ],
        "boxscore": {"teams": [
            {"homeAway": "home", "team": {"id": hid}, "statistics": [
                {"name": "possessionPct", "displayValue": "61.4"}, {"name": "totalShots", "displayValue": "10"},
                {"name": "shotsOnTarget", "displayValue": "4"}, {"name": "saves", "displayValue": "2"},
                {"name": "accuratePasses", "displayValue": "400"}, {"name": "totalPasses", "displayValue": "500"},
                {"name": "shotPct", "displayValue": "0.4"}]},
            {"homeAway": "away", "team": {"id": aid}, "statistics": [
                {"name": "possessionPct", "displayValue": "38.6"}, {"name": "totalShots", "displayValue": "3"}]},
        ]},
        "commentary": [
            {"sequence": 0, "time": {"displayValue": ""}, "text": "Lineups are announced and players are warming up."},
            {"sequence": 1, "time": {"displayValue": "12'"}, "text": "Goal! Alpha 1, Beta 0."},
            {"sequence": 2, "time": {"displayValue": "58'"}, "text": "Substitution, Beta."},
        ],
    }


def make_app(client=None, prober=None, espn_client=None, highlight_opener=None, **overrides):
    fd, path = tempfile.mkstemp(suffix=".db")
    os.close(fd)
    os.unlink(path)
    settings = {"database_path": path, "api_key": "test", "enable_scheduler": False, "seed_competitions": False,
                "highlights_enabled": highlight_opener is not None, **overrides}
    cfg = Config.from_env(env_file=None, **settings)
    # never the network in tests
    app = create_app(cfg, client=client or FakeClient(sample_payload()), prober=prober,
                     espn_client=espn_client or FakeEspnClient(enabled=False),
                     highlight_opener=highlight_opener or _no_network)
    app.config["RESOLVE_STREAM_HOSTS"] = False  # no DNS lookups in tests
    return app, path


def _no_network(*_a, **_k):
    raise AssertionError("tests must not reach the network")


def youtube_feed(entries) -> bytes:
    """TEST DATA shaped like a YouTube channel RSS feed. entries: (video_id, title, published iso)."""
    items = "".join(
        f"<entry><yt:videoId>{vid}</yt:videoId><title>{title}</title><published>{pub}</published></entry>"
        for vid, title, pub in entries)
    return (f'<?xml version="1.0"?><feed xmlns="http://www.w3.org/2005/Atom" '
            f'xmlns:yt="http://www.youtube.com/xml/schemas/2015"><title>Channel</title>{items}</feed>').encode()


def cleanup_db(path):
    for suffix in ("", "-wal", "-shm"):
        try:
            os.unlink(path + suffix)
        except OSError:
            pass
