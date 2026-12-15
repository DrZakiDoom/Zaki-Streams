import unittest

from app.db import connect
from app.services.football_api import AUTH, RATE_LIMIT, ApiError

from .helpers import (FakeClient, cleanup_db, make_app, sample_payload, scorers_payload, standings_payload)


class StandingsTests(unittest.TestCase):
    def setUp(self):
        self.payload = sample_payload()
        self.client = FakeClient(self.payload, standings={"TL": standings_payload()}, scorers={"TL": scorers_payload()})
        self.app, self.path = make_app(self.client)
        self.sync = self.app.extensions["football"]["sync"]
        self.sync.sync_today()
        self.c = self.app.test_client()
        self.comp_id = self.c.get("/api/competitions").get_json()["competitions"][0]["id"]

    def tearDown(self):
        cleanup_db(self.path)

    def db_value(self, sql, *args):
        conn = connect(self.path)
        try:
            return conn.execute(sql, args).fetchone()[0]
        finally:
            conn.close()

    def test_table_stored_and_served(self):
        self.assertEqual(self.sync.sync_competition_tables(self.comp_id), {"standings": True, "scorers": True})
        d = self.c.get(f"/api/competitions/{self.comp_id}/standings").get_json()
        self.assertEqual(d["season"], "2026/27")
        [group] = d["groups"]  # HOME table skipped, only TOTAL kept
        rows = group["rows"]
        self.assertEqual([r["team"]["short_name"] for r in rows], ["Alpha", "Gamma", "Beta", "Delta"])
        self.assertEqual((rows[0]["points"], rows[0]["goal_difference"]), (31, 15))
        self.assertEqual(rows[0]["form"], ["W", "W", "D", "L", "W"])
        self.assertEqual(rows[2]["form"], [])
        self.assertTrue(d["competition"]["has_table"])

    def test_matchday_is_not_a_group(self):
        payload = standings_payload()
        payload["standings"][0]["group"] = "Matchday"  # as sent by the live API for league tables
        self.client.standings["TL"] = payload
        self.sync.sync_competition_tables(self.comp_id)
        [group] = self.c.get(f"/api/competitions/{self.comp_id}/standings").get_json()["groups"]
        self.assertIsNone(group["name"])

    def test_resync_replaces_rows(self):
        self.sync.sync_competition_tables(self.comp_id)
        self.client.standings["TL"] = standings_payload(points_alpha=34)
        self.sync.sync_competition_tables(self.comp_id)
        self.assertEqual(self.db_value("SELECT COUNT(*) FROM standings"), 4)
        rows = self.c.get(f"/api/competitions/{self.comp_id}/standings").get_json()["groups"][0]["rows"]
        self.assertEqual(rows[0]["points"], 34)

    def test_scorers(self):
        self.sync.sync_competition_tables(self.comp_id)
        d = self.c.get(f"/api/competitions/{self.comp_id}/scorers").get_json()
        self.assertEqual([s["player"]["name"] for s in d["scorers"]], ["Home Striker", "Gamma Forward"])
        self.assertEqual(d["scorers"][0]["goals"], 14)
        self.assertIsNone(d["scorers"][1]["assists"])  # not sent -> not invented

    def test_teams_from_table_or_matches(self):
        before = self.c.get(f"/api/competitions/{self.comp_id}/teams").get_json()["teams"]
        self.assertEqual(len(before), 4)  # from matches (TBD teams excluded)
        self.sync.sync_competition_tables(self.comp_id)
        after = self.c.get(f"/api/competitions/{self.comp_id}/teams").get_json()["teams"]
        self.assertEqual(sorted(t["name"] for t in after), ["Alpha FC", "Beta FC", "Delta FC", "Gamma FC"])

    def test_no_table_for_competition(self):
        self.client.standings["TL"] = {"season": standings_payload()["season"], "standings": []}
        self.client.scorers["TL"] = ApiError(AUTH, "not in plan", 403)
        self.assertEqual(self.sync.sync_competition_tables(self.comp_id), {"standings": False, "scorers": False})
        d = self.c.get(f"/api/competitions/{self.comp_id}/standings").get_json()
        self.assertEqual(d["groups"], [])
        self.assertIs(d["competition"]["has_table"], False)
        self.assertIs(d["competition"]["has_scorers"], False)
        self.assertEqual(self.sync.standings_candidates(5), [])  # not retried for 24 h

    def test_finished_match_marks_table_stale(self):
        self.sync.sync_competition_tables(self.comp_id)
        self.assertEqual(self.sync.standings_candidates(5), [])
        payload = sample_payload()
        payload["matches"][0]["status"] = "FINISHED"  # the live match ends
        self.client.payload = payload
        self.sync.sync_today()
        self.assertEqual(self.db_value("SELECT standings_stale FROM competitions"), 1)
        self.assertEqual(self.sync.standings_candidates(5), [self.comp_id])
        self.assertEqual(self.sync.sync_standings_batch(), 1)
        self.assertEqual(self.db_value("SELECT standings_stale FROM competitions"), 0)

    def test_batch_stops_on_rate_limit(self):
        self.client.standings["TL"] = ApiError(RATE_LIMIT, "slow down")
        self.assertEqual(self.sync.sync_standings_batch(), 0)
        self.assertEqual(self.sync.standings_candidates(5), [self.comp_id])  # still due

    def test_on_demand_fetch_once_and_live_event(self):
        broker = self.app.extensions["football"]["events"]
        q = broker.subscribe()
        self.c.get(f"/api/competitions/{self.comp_id}/standings")
        self.c.get(f"/api/competitions/{self.comp_id}/scorers")
        self.assertEqual(self.client.table_calls, [("standings", "TL"), ("scorers", "TL")])
        event = q.get_nowait()
        self.assertEqual((event["type"], event["data"]["competition_id"]), ("standings", self.comp_id))

    def test_competition_list_flags_and_404(self):
        comp = self.c.get("/api/competitions").get_json()["competitions"][0]
        self.assertIsNone(comp["has_table"])  # never checked yet
        for path in ("standings", "scorers", "teams"):
            self.assertEqual(self.c.get(f"/api/competitions/999/{path}").status_code, 404)

    def test_change_carries_competition(self):
        q = self.app.extensions["football"]["events"].subscribe()
        payload = sample_payload()
        payload["matches"][0]["score"]["fullTime"] = {"home": 3, "away": 0}
        self.client.payload = payload
        self.sync.sync_today()
        change = q.get_nowait()["data"]["changes"][0]
        self.assertEqual(change["competition_id"], self.comp_id)


if __name__ == "__main__":
    unittest.main()
