import json
import sqlite3
import unittest

from app.db import connect, init_db
from app.services.football_api import AUTH, RATE_LIMIT, ApiError

from .helpers import FakeClient, cleanup_db, detail_payload, make_app, sample_payload


def internal_id(path, external_id):
    conn = connect(path)
    try:
        return conn.execute("SELECT match_id FROM matches WHERE external_match_id = ?", (external_id,)).fetchone()[0]
    finally:
        conn.close()


class DetailSyncTests(unittest.TestCase):
    def setUp(self):
        self.payload = sample_payload()
        self.client = FakeClient(self.payload, details={101: detail_payload(self.payload["matches"][0])})
        self.app, self.path = make_app(self.client)
        self.sync = self.app.extensions["football"]["sync"]
        self.sync.sync_today()
        self.live_id = internal_id(self.path, 101)
        self.c = self.app.test_client()

    def tearDown(self):
        cleanup_db(self.path)

    def details(self, mid=None):
        return self.c.get(f"/api/matches/{mid or self.live_id}/details").get_json()

    def test_full_details_stored_and_served(self):
        result = self.sync.sync_match_details(self.live_id)
        self.assertEqual(result, {"events": True, "lineups": True, "statistics": True, "changed": True})
        d = self.details()
        self.assertEqual(d["available"], {"events": True, "lineups": True, "statistics": True})
        self.assertTrue(d["details_supported"])

        types = [(e["type"], e["side"], e["minute"]) for e in d["events"]]
        self.assertEqual(types, [("GOAL", "home", 23), ("YELLOW_CARD", "away", 45),
                                 ("RED_CARD", "away", 60), ("SUBSTITUTION", "away", 61)])
        goal = d["events"][0]
        self.assertEqual((goal["player"], goal["related_player"], goal["description"]),
                         ("Home Striker", "Home Defender", "1-0"))
        self.assertEqual(d["events"][1]["additional_time"], 2)
        self.assertEqual(d["events"][2]["description"], "Second yellow card")
        sub = d["events"][3]
        self.assertEqual((sub["player"], sub["related_player"]), ("Away Sub", "Away Keeper"))

        home = d["lineups"]["home"]
        self.assertEqual(home["formation"], "4-3-3")
        self.assertEqual([p["name"] for p in home["starting"]], ["Home Keeper", "Home Defender", "Home Striker"])
        self.assertTrue(home["starting"][1]["captain"])
        self.assertEqual(home["bench"][0]["number"], 14)

        stats = d["statistics"]
        self.assertEqual((stats["home"]["possession"], stats["away"]["possession"]), (58, 42))  # "42%" parsed
        self.assertEqual(stats["home"]["shots_on_target"], 4)
        self.assertEqual(stats["away"]["extra"], {"saves": 3})
        self.assertIsNone(stats["home"]["passes"])  # not sent -> stays empty, never invented

        match = self.c.get(f"/api/matches/{self.live_id}").get_json()["match"]
        self.assertEqual(match["venue"], "Test Arena")

    def test_resync_replaces_rather_than_duplicates(self):
        self.sync.sync_match_details(self.live_id)
        second = self.sync.sync_match_details(self.live_id)
        self.assertFalse(second["changed"])
        d = self.details()
        self.assertEqual(len(d["events"]), 4)
        self.assertEqual(len(d["lineups"]["home"]["starting"]), 3)

    def test_new_goal_publishes_details_change(self):
        broker = self.app.extensions["football"]["events"]
        self.sync.sync_match_details(self.live_id)
        q = broker.subscribe()
        detail = detail_payload(self.payload["matches"][0])
        detail["goals"].append({"minute": 70, "type": "PENALTY", "team": {"id": detail["homeTeam"]["id"]},
                                "scorer": {"id": 1002, "name": "Home Striker"}, "score": {"home": 2, "away": 0}})
        detail["score"]["fullTime"] = {"home": 2, "away": 0}
        self.client.details[101] = detail
        self.sync.sync_match_details(self.live_id)
        event = q.get_nowait()
        [change] = event["data"]["changes"]
        self.assertTrue(change["details_changed"])
        self.assertTrue(change["score_changed"])
        self.assertEqual(self.details()["events"][-1]["type"], "PENALTY")

    def test_plan_without_details(self):
        self.client.details = {}  # every response has core fields only
        finished = internal_id(self.path, 103)
        self.sync.sync_match_details(finished)
        d = self.details(finished)
        self.assertEqual(d["available"], {"events": False, "lineups": False, "statistics": False})
        self.assertEqual(d["events"], [])
        self.assertIsNone(d["statistics"])
        for _ in range(4):
            self.sync.sync_match_details(finished)
        self.assertIs(self.sync.details_supported, False)

    def test_auth_error_marks_unsupported_without_breaking_status(self):
        self.client.details = {101: ApiError(AUTH, "plan", 403)}
        with self.assertRaises(ApiError):
            self.sync.sync_match_details(self.live_id)
        self.assertIs(self.sync.details_supported, False)
        self.assertEqual(self.sync.state["status"], "connected")  # banner unaffected

    def test_candidates_and_batch(self):
        ids = self.sync.detail_candidates(10)
        self.assertEqual(ids[0], self.live_id)  # live first
        self.assertIn(internal_id(self.path, 103), ids)  # just finished, not final yet
        self.assertNotIn(internal_id(self.path, 102), ids)  # kick-off in 3 h: lineups not due yet
        self.assertNotIn(internal_id(self.path, 104), ids)  # kick-off in 2 days
        self.assertEqual(len(ids), 2)
        self.assertEqual(self.sync.sync_details_batch(), 2)
        # live was just checked; finished match is now final -> nothing due
        self.assertEqual(self.sync.detail_candidates(10), [])

    def test_batch_stops_on_rate_limit(self):
        self.client.details = {101: ApiError(RATE_LIMIT, "slow down")}
        self.assertEqual(self.sync.sync_details_batch(), 0)
        self.assertEqual(self.client.detail_calls, [101])

    def test_on_demand_fetch_once(self):
        self.details()
        self.details()
        self.assertEqual(self.client.detail_calls, [101])
        self.assertEqual(self.c.get("/api/matches/9999/details").status_code, 404)

    def test_no_on_demand_fetch_for_far_future_match(self):
        self.details(internal_id(self.path, 104))
        self.assertEqual(self.client.detail_calls, [])


class MigrationTests(unittest.TestCase):
    def test_old_database_gets_new_columns(self):
        app, path = make_app()
        cleanup_db(path)
        conn = sqlite3.connect(path)
        conn.executescript("""
            CREATE TABLE matches (match_id INTEGER PRIMARY KEY, external_match_id INTEGER UNIQUE,
                competition_id INTEGER NOT NULL, home_team_id INTEGER, away_team_id INTEGER,
                kickoff_time TEXT NOT NULL, match_status TEXT NOT NULL, last_updated TEXT NOT NULL);
            CREATE TABLE match_lineups (lineup_id INTEGER PRIMARY KEY, match_id INTEGER NOT NULL);
            CREATE TABLE match_statistics (statistic_id INTEGER PRIMARY KEY, match_id INTEGER NOT NULL);
        """)
        conn.close()
        try:
            init_db(path)
            conn = connect(path)
            cols = {r[1] for r in conn.execute("PRAGMA table_info(matches)")}
            self.assertTrue({"details_checked_at", "details_final", "stats_available"} <= cols)
            self.assertIn("shirt_number", {r[1] for r in conn.execute("PRAGMA table_info(match_lineups)")})
            conn.close()
            init_db(path)  # running again is harmless
        finally:
            cleanup_db(path)


if __name__ == "__main__":
    unittest.main()
