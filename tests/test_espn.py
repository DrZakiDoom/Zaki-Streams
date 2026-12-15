"""ESPN supplement: linking, storing details and commentary, error handling. TEST DATA only."""
import io
import json
import unittest
import urllib.error
from datetime import date, datetime, timedelta, timezone
from unittest import mock

from app.db import connect
from app.services import espn
from app.services.espn import (EspnClient, event_kind, find_event, name_similarity, parse_minute,
                               position_group)
from app.services.football_api import CLIENT, RATE_LIMIT, ApiError

from .helpers import (FakeClient, FakeEspnClient, cleanup_db, detail_payload, espn_event, espn_summary, make_app,
                      make_match, sample_payload)


def internal_id(path, external_id):
    conn = connect(path)
    try:
        return conn.execute("SELECT match_id FROM matches WHERE external_match_id = ?", (external_id,)).fetchone()[0]
    finally:
        conn.close()


def our_match(kickoff, home=("Alpha FC", "Alpha"), away=("Beta FC", "Beta")):
    return {"kickoff_time": kickoff.strftime("%Y-%m-%dT%H:%M:%SZ"), "home_name": home[0], "home_short": home[1],
            "away_name": away[0], "away_short": away[1]}


class ParsingTests(unittest.TestCase):
    def test_name_similarity(self):
        self.assertEqual(name_similarity(["Manchester United FC", "Man United"], ["Manchester United"]), 1.0)
        self.assertGreaterEqual(name_similarity(["Brighton & Hove Albion FC", "Brighton Hove"],
                                                ["Brighton & Hove Albion"]), 0.9)
        self.assertGreaterEqual(name_similarity(["AFC Bournemouth", "Bournemouth"], ["AFC Bournemouth"]), 0.9)
        self.assertLess(name_similarity(["Arsenal FC", "Arsenal"], ["Chelsea"]), 0.5)

    def test_find_event(self):
        k = datetime(2026, 12, 13, 15, 0, tzinfo=timezone.utc)
        events = [espn_event(1, k, (10, "Gamma"), (11, "Delta")), espn_event(2, k, (12, "Alpha"), (13, "Beta"))]
        self.assertEqual(find_event(our_match(k), events), 2)

    def test_no_link_when_kickoff_differs_swapped_or_ambiguous(self):
        k = datetime(2026, 12, 13, 15, 0, tzinfo=timezone.utc)
        self.assertIsNone(find_event(our_match(k), [espn_event(2, k + timedelta(hours=3), (1, "Alpha"), (2, "Beta"))]))
        self.assertIsNone(find_event(our_match(k), [espn_event(3, k, (2, "Beta"), (1, "Alpha"))]))
        twins = [espn_event(4, k, (1, "Alpha"), (2, "Beta")), espn_event(5, k, (3, "Alpha"), (4, "Beta"))]
        self.assertIsNone(find_event(our_match(k), twins))

    def test_minutes_kinds_positions(self):
        self.assertEqual(parse_minute({"displayValue": "90'+3'"}), (90, 3))
        self.assertEqual(parse_minute({"displayValue": "32'"}), (32, None))
        self.assertEqual(event_kind("penalty---scored", ""), "PENALTY")
        self.assertEqual(event_kind("penalty---missed", ""), "MISSED_PENALTY")
        self.assertEqual(event_kind("own-goal", ""), "OWN_GOAL")
        self.assertEqual(event_kind("goal---volley", ""), "GOAL")
        self.assertEqual(event_kind("red-card", "second yellow"), "RED_CARD")
        self.assertIsNone(event_kind("start-delay", ""))
        self.assertEqual([position_group(p) for p in ("G", "CD-L", "LB", "DM", "AM-R", "F", "SUB")],
                         ["Goalkeeper", "Defence", "Defence", "Midfield", "Midfield", "Offence", None])


class OverdueResultTests(unittest.TestCase):
    """football-data.org keeps serving a pre-match copy of a finished game; ESPN has the result."""

    def setUp(self):
        patcher = mock.patch.dict(espn.LEAGUES, {"TL": "tst.1"})
        patcher.start()
        self.addCleanup(patcher.stop)
        now = datetime.now(timezone.utc).replace(second=0, microsecond=0)
        self.kickoff = now - timedelta(hours=4)
        self.payload = {"matches": [
            make_match(201, "TIMED", self.kickoff, (1, "Alpha"), (2, "Beta"), lastUpdated="2026-01-01T00:00:00Z"),
            make_match(202, "TIMED", now - timedelta(hours=1), (3, "Gamma"), (4, "Delta"))]}  # not overdue yet
        summary = espn_summary(900, state="post")
        for c, score in zip(summary["header"]["competitions"][0]["competitors"], ("2", "1")):
            c["score"] = score
        self.espn = FakeEspnClient(
            scoreboards={("tst.1", self.kickoff.date().isoformat()): [
                espn_event(900, self.kickoff, (70, "Alpha"), (71, "Beta"))]},
            summaries={900: summary})
        self.app, self.path = make_app(FakeClient(self.payload), espn_client=self.espn)
        self.sync = self.app.extensions["football"]["sync"]
        self.supplement = self.app.extensions["football"]["supplement"]
        self.sync.sync_today()

    def tearDown(self):
        cleanup_db(self.path)

    def row(self, external_id):
        conn = connect(self.path)
        try:
            return tuple(conn.execute("SELECT match_status, home_score, away_score FROM matches "
                                      "WHERE external_match_id = ?", (external_id,)).fetchone())
        finally:
            conn.close()

    def test_result_filled_from_espn_and_kept(self):
        self.assertEqual(self.supplement.fix_overdue_results(), 1)
        self.assertEqual(self.row(201), ("COMPLETED", 2, 1))
        self.assertEqual(self.row(202), ("SCHEDULED", None, None))  # kicked off only an hour ago
        # the same stale football-data.org copy again doesn't undo it
        self.sync.sync_today()
        self.assertEqual(self.row(201), ("COMPLETED", 2, 1))
        # a newer football-data.org copy is still the authority
        fresh = self.payload["matches"][0]
        fresh.update(status="FINISHED", lastUpdated="2099-01-01T00:00:00Z")
        fresh["score"]["fullTime"] = {"home": 2, "away": 1}
        self.sync.sync_today()
        self.assertEqual(self.row(201), ("COMPLETED", 2, 1))
        conn = connect(self.path)
        try:
            raw = conn.execute("SELECT raw_status, api_updated_at FROM matches WHERE external_match_id = 201").fetchone()
        finally:
            conn.close()
        self.assertEqual(tuple(raw), ("FINISHED", "2099-01-01T00:00:00Z"))

    def test_nothing_changes_until_espn_says_final(self):
        self.espn.summaries[900]["header"]["competitions"][0]["status"]["type"] = {"state": "in", "completed": False}
        self.assertEqual(self.supplement.fix_overdue_results(), 0)
        self.assertEqual(self.row(201), ("SCHEDULED", None, None))


class SupplementFlowTests(unittest.TestCase):
    def setUp(self):
        patcher = mock.patch.dict(espn.LEAGUES, {"TL": "tst.1"})
        patcher.start()
        self.addCleanup(patcher.stop)
        self.payload = sample_payload()
        live = self.payload["matches"][0]
        self.kickoff = datetime.fromisoformat(live["utcDate"].replace("Z", "+00:00"))
        day = self.kickoff.date().isoformat()
        self.espn = FakeEspnClient(
            scoreboards={("tst.1", day): [espn_event(900, self.kickoff, (70, "Alpha"), (71, "Beta")),
                                          espn_event(901, self.kickoff, (72, "Unrelated"), (73, "Other"))]},
            summaries={900: espn_summary(900)})
        self.app, self.path = make_app(FakeClient(self.payload), espn_client=self.espn)
        self.sync = self.app.extensions["football"]["sync"]
        self.supplement = self.app.extensions["football"]["supplement"]
        self.sync.sync_today()
        self.live_id = internal_id(self.path, 101)
        self.c = self.app.test_client()

    def tearDown(self):
        cleanup_db(self.path)

    def details(self, mid=None):
        return self.c.get(f"/api/matches/{mid or self.live_id}/details").get_json()

    def age(self, column, match_id=None):
        conn = connect(self.path)
        conn.execute(f"UPDATE matches SET {column} = '2000-01-01T00:00:00Z' WHERE match_id = ?",
                     (match_id or self.live_id,))
        conn.commit()
        conn.close()

    def test_fills_details_and_commentary(self):
        d = self.details()
        self.assertEqual(self.espn.calls[0][0], "scoreboard")
        self.assertEqual(self.espn.calls[1], ("summary", "tst.1", 900))
        self.assertEqual(d["source"], "espn")
        self.assertEqual(d["available"], {"events": True, "lineups": True, "statistics": True})

        events = [(e["type"], e["side"], e["minute"], e["additional_time"]) for e in d["events"]]
        self.assertEqual(events, [("GOAL", "home", 12, None), ("YELLOW_CARD", "away", 45, 1),
                                  ("SUBSTITUTION", "away", 58, None), ("PENALTY", "home", 70, None)])
        self.assertEqual((d["events"][0]["player"], d["events"][0]["related_player"]), ("Es Home Nine", "Es Home Back"))
        sub = d["events"][2]  # ESPN: "X replaces Y" -> X came on
        self.assertEqual((sub["player"], sub["related_player"]), ("Es Away Bench", "Es Away Mid"))

        home = d["lineups"]["home"]
        self.assertEqual(home["formation"], "4-3-3")
        self.assertEqual([p["name"] for p in home["starting"]], ["Es Home Keeper", "Es Home Back", "Es Home Nine"])
        self.assertEqual([p["position"] for p in home["starting"]], ["Goalkeeper", "Defence", "Offence"])
        self.assertEqual(home["bench"][0]["name"], "Es Home Bench")
        self.assertEqual(d["lineups"]["away"]["bench"][0]["number"], 17)

        stats = d["statistics"]
        self.assertEqual((stats["home"]["possession"], stats["away"]["possession"]), (61, 39))
        self.assertEqual(stats["home"]["pass_accuracy"], 80)  # 400 of 500, not ESPN's rounded 0.8
        self.assertIsNone(stats["away"]["shots_on_target"])   # not sent: shown as "-", not 0
        self.assertEqual(stats["home"]["extra"], {"saves": 2, "accurate_passes": 400})

        self.assertEqual([c["text"] for c in d["commentary"]][0], "Substitution, Beta.")  # newest first
        self.assertEqual(len(d["commentary"]), 3)

    def test_lineup_players_carry_role_and_match_events(self):
        d = self.details()
        home = {p["name"]: p for p in d["lineups"]["home"]["starting"]}
        self.assertEqual((home["Es Home Back"]["role"], home["Es Home Keeper"]["role"]), ("CD-L", "G"))
        self.assertEqual(home["Es Home Nine"]["events"]["goals"], 2)  # open play + penalty, not the shoot-out kick
        self.assertIsNone(home["Es Home Keeper"]["events"])
        away = d["lineups"]["away"]
        mid = next(p for p in away["starting"] if p["name"] == "Es Away Mid")
        self.assertEqual((mid["events"]["yellow"], mid["events"]["sub_off"]), (True, 58))
        self.assertEqual(away["bench"][0]["events"]["sub_on"], 58)
        self.assertIsNone(away["bench"][0]["role"])  # bench players get no pitch role

    def test_not_fetched_again_until_due(self):
        self.details()
        self.details()
        self.assertEqual(len(self.espn.calls), 2)
        self.age("sup_checked_at")
        self.details()
        self.assertEqual(self.espn.calls[-1], ("summary", "tst.1", 900))
        self.assertEqual(len(self.espn.calls), 3)  # already linked: no second scoreboard

    def test_change_is_published_for_live_pages(self):
        q = self.app.extensions["football"]["events"].subscribe()
        self.details()
        published = []
        while not q.empty():
            published.append(q.get_nowait())
        self.assertTrue(any("details_changed" in json.dumps(p) for p in published))

    def test_watched_matches_refresh_from_scheduler(self):
        self.details()
        self.age("sup_checked_at")
        self.supplement.refresh_watched()
        self.assertEqual(len(self.espn.calls), 3)

    def test_unlinked_match_checks_previous_day_then_stops(self):
        fid = internal_id(self.path, 103)  # finished yesterday: not on the scoreboards we provide
        d = self.details(fid)
        self.assertEqual(d["coverage"], "no_match")
        self.assertIsNone(d["source"])
        self.assertEqual([c[0] for c in self.espn.calls], ["scoreboard", "scoreboard"])  # day + day before
        calls = len(self.espn.calls)
        self.details(fid)
        self.assertEqual(len(self.espn.calls), calls)

    def test_unknown_competition_is_not_covered(self):
        with mock.patch.dict(espn.LEAGUES, {}, clear=True):
            d = self.details()
        self.assertEqual(d["coverage"], "not_covered")
        self.assertEqual(self.espn.calls, [])

    def test_far_future_match_costs_nothing(self):
        self.details(internal_id(self.path, 102))  # kicks off in 3 hours
        self.assertEqual(self.espn.calls, [])

    def test_rate_limit_pauses_requests(self):
        self.espn.error = ApiError(RATE_LIMIT, "HTTP 429", 429, retry_after=120)
        self.details()
        self.assertEqual(self.supplement.state["status"], "rate_limited")
        self.age("sup_link_checked_at")
        self.details()
        self.assertEqual(len(self.espn.calls), 1)

    def test_football_data_details_take_priority(self):
        client = FakeClient(self.payload, details={101: detail_payload(self.payload["matches"][0])})
        other = FakeEspnClient()
        app, path = make_app(client, espn_client=other)
        try:
            app.extensions["football"]["sync"].sync_today()
            d = app.test_client().get(f"/api/matches/{internal_id(path, 101)}/details").get_json()
            self.assertEqual(d["source"], "football-data")
            self.assertEqual(other.calls, [])
        finally:
            cleanup_db(path)

    def test_football_data_resync_keeps_espn_events(self):
        self.details()
        self.sync.sync_match_details(self.live_id)  # football-data free plan: no detail sections
        d = self.details()
        self.assertTrue(d["available"]["events"])
        self.assertEqual(len(d["events"]), 4)

    def test_switched_off(self):
        app, path = make_app(FakeClient(self.payload))  # helpers default: ESPN off
        try:
            app.extensions["football"]["sync"].sync_today()
            d = app.test_client().get(f"/api/matches/{internal_id(path, 101)}/details").get_json()
            self.assertFalse(d["supplement_enabled"])
            self.assertEqual(d["commentary"], [])
        finally:
            cleanup_db(path)

    def test_admin_status(self):
        self.details()
        status = self.supplement.status()
        self.assertEqual((status["provider"], status["enabled"], status["watched_matches"]), ("espn", True, 1))


class _Resp(io.BytesIO):
    def __enter__(self):
        return self

    def __exit__(self, *a):
        self.close()


class ClientTests(unittest.TestCase):
    def make(self, body, per_minute=30):
        self.seen = []

        def opener(req, timeout=None):
            self.seen.append(req)
            if isinstance(body, Exception):
                raise body
            return _Resp(json.dumps(body).encode())
        return EspnClient("https://espn.test/soccer", per_minute=per_minute, opener=opener)

    def test_scoreboard_url(self):
        c = self.make({"events": []})
        c.scoreboard("eng.1", date(2026, 12, 13))
        self.assertEqual(self.seen[0].full_url, "https://espn.test/soccer/eng.1/scoreboard?dates=20261213")

    def test_summary_checks_event_id(self):
        with self.assertRaises(ApiError):
            self.make({"header": {"id": "5"}}).summary("eng.1", 6)
        self.assertEqual(self.make({"header": {"id": "6"}}).summary("eng.1", 6)["header"]["id"], "6")

    def test_rejects_bad_league_and_limits_rate(self):
        c = self.make({"events": []}, per_minute=1)
        with self.assertRaises(ApiError) as ctx:
            c.scoreboard("../x", date(2026, 12, 13))
        self.assertEqual(ctx.exception.kind, CLIENT)
        c.scoreboard("eng.1", date(2026, 12, 13))
        with self.assertRaises(ApiError) as ctx:
            c.scoreboard("eng.1", date(2026, 12, 14))
        self.assertEqual(ctx.exception.kind, RATE_LIMIT)

    def test_http_errors(self):
        err = urllib.error.HTTPError("https://espn.test", 429, "Too Many", {}, io.BytesIO(b""))
        with self.assertRaises(ApiError) as ctx:
            self.make(err).scoreboard("eng.1", date(2026, 12, 13))
        self.assertEqual(ctx.exception.kind, RATE_LIMIT)

    def test_off_switch(self):
        c = EspnClient("https://espn.test/soccer", enabled=False)
        with self.assertRaises(ApiError):
            c.scoreboard("eng.1", date(2026, 12, 13))


class SaudiScheduleTests(unittest.TestCase):
    def test_sync_saudi_pro_league_schedule(self):
        today = datetime.now(timezone.utc).date()
        kickoff = datetime(today.year, today.month, today.day, 17, 0, tzinfo=timezone.utc)
        ev = espn_event(401900851, kickoff, (21964, "Al Hazem"), (22022, "Al Qadsiah"))
        ev["competitions"][0]["status"] = {"displayClock": "17'", "type": {"name": "STATUS_FIRST_HALF", "state": "in"}}
        ev["competitions"][0]["competitors"][0]["score"] = "0"
        ev["competitions"][0]["competitors"][1]["score"] = "2"

        app, db_path = make_app(client=FakeClient(sample_payload()), espn_client=FakeEspnClient(scoreboards={
            ("ksa.1", today.isoformat()): [ev],
        }))
        try:
            sup = app.extensions["football"]["supplement"]
            changed = sup.sync_schedule_window(days_back=0, days_ahead=0)
            self.assertEqual(changed, 1)
            client = app.test_client()
            comps = client.get("/api/competitions").get_json()["competitions"]
            ksa = next((c for c in comps if c["code"] == "KSA"), None)
            self.assertIsNotNone(ksa)
            self.assertEqual(ksa["name"], "Saudi Pro League")
            self.assertTrue(ksa["featured"])
            matches = client.get(f"/api/matches?competition={ksa['id']}").get_json()["matches"]
            self.assertEqual(len(matches), 1)
            self.assertEqual(matches[0]["status"], "LIVE")
            self.assertEqual(matches[0]["score"]["home"], 0)
            self.assertEqual(matches[0]["score"]["away"], 2)
            self.assertEqual(matches[0]["minute"], 17)
        finally:
            cleanup_db(db_path)


if __name__ == "__main__":
    unittest.main()
