import unittest
from datetime import datetime, timedelta, timezone

from app.db import connect
from app.services.football_api import AUTH, NETWORK, ApiError
from app.services.sync import compute_score, map_status, store_matches

from .helpers import FakeClient, cleanup_db, make_app, make_match, sample_payload


class MappingTests(unittest.TestCase):
    def test_status_map(self):
        self.assertEqual(map_status("TIMED"), "SCHEDULED")
        self.assertEqual(map_status("IN_PLAY"), "LIVE")
        self.assertEqual(map_status("PAUSED"), "HALFTIME")
        self.assertEqual(map_status("FINISHED"), "COMPLETED")
        self.assertEqual(map_status("PENALTY_SHOOTOUT"), "PENALTIES")
        self.assertIsNone(map_status("SOMETHING_NEW"))

    def test_penalty_score_rebuilt(self):
        score = {"duration": "PENALTY_SHOOTOUT", "fullTime": {"home": 5, "away": 4},
                 "halfTime": {"home": 0, "away": 1}, "regularTime": {"home": 1, "away": 1},
                 "extraTime": {"home": 0, "away": 0}, "penalties": {"home": 4, "away": 3}}
        self.assertEqual(compute_score(score), (1, 1, 0, 1, 4, 3))

    def test_penalty_score_without_regular_time(self):
        score = {"duration": "PENALTY_SHOOTOUT", "fullTime": {"home": 5, "away": 4},
                 "penalties": {"home": 4, "away": 3}}
        self.assertEqual(compute_score(score)[:2], (1, 1))


class SyncTests(unittest.TestCase):
    def setUp(self):
        self.app, self.path = make_app()
        self.sync = self.app.extensions["football"]["sync"]

    def tearDown(self):
        cleanup_db(self.path)

    def count(self, table):
        conn = connect(self.path)
        try:
            return conn.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0]
        finally:
            conn.close()

    def test_store_and_idempotent(self):
        stats = self.sync.sync_today()
        self.assertEqual(stats, {"received": 4, "stored": 4, "rejected": 0, "changed": 4})
        stats = self.sync.sync_today()
        self.assertEqual(stats["changed"], 0)
        self.assertEqual(self.count("matches"), 4)
        self.assertEqual(self.count("teams"), 4)
        self.assertEqual(self.count("competitions"), 1)
        self.assertEqual(self.sync.state["status"], "connected")

    def test_score_update_detected(self):
        self.sync.sync_today()
        payload = sample_payload()
        payload["matches"][0]["score"]["fullTime"] = {"home": 2, "away": 0}
        self.sync.client.payload = payload
        self.assertEqual(self.sync.sync_today()["changed"], 1)

    def stored(self, external_id):
        conn = connect(self.path)
        try:
            return conn.execute("SELECT match_status, home_score, away_score FROM matches WHERE external_match_id = ?",
                                (external_id,)).fetchone()
        finally:
            conn.close()

    def test_old_cached_copy_never_overwrites_a_result(self):
        """football-data.org answered one date range with a pre-match copy of finished games."""
        self.sync.sync_today()
        self.assertEqual(tuple(self.stored(103)), ("COMPLETED", 2, 2))
        stale = sample_payload()
        old = stale["matches"][2]  # match 103, finished 2-2
        old.update(status="TIMED", lastUpdated="2020-01-01T00:00:00Z")
        old["score"]["fullTime"] = {"home": None, "away": None}
        old["score"]["halfTime"] = {"home": None, "away": None}
        self.sync.client.payload = stale
        self.assertEqual(self.sync.sync_today()["changed"], 0)
        self.assertEqual(tuple(self.stored(103)), ("COMPLETED", 2, 2))
        # the same without any lastUpdated: a finished match still doesn't go back to "not started"
        del old["lastUpdated"]
        self.sync.sync_today()
        self.assertEqual(tuple(self.stored(103)), ("COMPLETED", 2, 2))

    def test_older_live_score_is_ignored_newer_is_applied(self):
        self.sync.sync_today()
        payload = sample_payload()
        live = payload["matches"][0]  # match 101, live 1-0
        live["score"]["fullTime"] = {"home": 0, "away": 0}
        live["lastUpdated"] = "2020-01-01T00:00:00Z"
        self.sync.client.payload = payload
        self.sync.sync_today()
        self.assertEqual(tuple(self.stored(101))[1:], (1, 0))
        live["score"]["fullTime"] = {"home": 2, "away": 0}
        live["lastUpdated"] = "2099-01-01T00:00:00Z"
        self.sync.sync_today()
        self.assertEqual(tuple(self.stored(101))[1:], (2, 0))

    def test_invalid_records_rejected(self):
        conn = connect(self.path)
        now = datetime.now(timezone.utc)
        bad = [{"id": "x"}, make_match(7, "WEIRD", now), make_match(8, "TIMED", now, utcDate="not a date")]
        stats = store_matches(conn, {"matches": bad + [make_match(9, "TIMED", now)]})
        conn.commit()
        conn.close()
        self.assertEqual((stats["stored"], stats["rejected"]), (1, 3))

    def test_tbd_teams_stored_as_null(self):
        self.sync.sync_today()
        conn = connect(self.path)
        row = conn.execute("SELECT home_team_id, away_team_id FROM matches WHERE external_match_id=104").fetchone()
        conn.close()
        self.assertEqual(tuple(row), (None, None))

    def test_failure_logged_and_state_updated(self):
        self.sync.client = FakeClient(error=ApiError(NETWORK, "down"))
        with self.assertRaises(ApiError):
            self.sync.sync_today()
        self.assertEqual(self.sync.state["status"], "disconnected")
        conn = connect(self.path)
        row = conn.execute("SELECT status, error_message FROM api_sync_logs ORDER BY log_id DESC").fetchone()
        conn.close()
        self.assertEqual(row["status"], "error")
        self.assertIn("NETWORK", row["error_message"])

    def test_auth_failure_state(self):
        self.sync.client = FakeClient(error=ApiError(AUTH, "bad key", 403))
        with self.assertRaises(ApiError):
            self.sync.sync_today()
        self.assertEqual(self.sync.state["status"], "auth_error")

    def test_ensure_range_skips_synced_window(self):
        self.sync.sync_fixture_window()
        calls = len(self.sync.client.calls)
        start, end = self.sync.fixture_window()
        self.sync.ensure_range(start, end)
        self.assertEqual(len(self.sync.client.calls), calls)
        self.sync.ensure_range(end + timedelta(days=1), end + timedelta(days=2))
        self.assertEqual(len(self.sync.client.calls), calls + 1)
        self.sync.ensure_range(end + timedelta(days=1), end + timedelta(days=2))  # cached
        self.assertEqual(len(self.sync.client.calls), calls + 1)

    def test_fast_polling_when_live(self):
        self.sync.sync_today()
        self.assertTrue(self.sync.needs_fast_polling())


if __name__ == "__main__":
    unittest.main()
