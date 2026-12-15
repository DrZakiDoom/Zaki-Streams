import unittest
from datetime import datetime, timedelta, timezone

from app.db import connect
from app.services.football_api import NETWORK, ApiError

from .helpers import FakeClient, cleanup_db, make_app


class RouteTests(unittest.TestCase):
    def setUp(self):
        self.app, self.path = make_app()
        self.sync = self.app.extensions["football"]["sync"]
        self.sync.sync_today()
        self.c = self.app.test_client()

    def tearDown(self):
        cleanup_db(self.path)

    def test_home(self):
        d = self.c.get("/api/home").get_json()
        self.assertEqual([m["status"] for m in d["live"]], ["LIVE"])
        self.assertEqual(d["live"][0]["score"]["home"], 1)
        self.assertEqual(len(d["upcoming"]), 2)
        self.assertEqual(d["recent"][0]["score"], {"home": 2, "away": 2, "ht_home": 0, "ht_away": 1,
                                                  "pen_home": None, "pen_away": None})

    def test_matches_filters(self):
        live = self.c.get("/api/matches?group=live").get_json()["matches"]
        self.assertEqual(len(live), 1)
        team = self.c.get("/api/matches?team=gamma").get_json()["matches"]
        self.assertEqual(len(team), 2)
        results = self.c.get("/api/matches?group=results&order=desc").get_json()["matches"]
        self.assertEqual(results[0]["status"], "COMPLETED")

    def test_date_range_filter(self):
        now = datetime.now(timezone.utc)
        frm, to = (now - timedelta(hours=2)).isoformat(), (now + timedelta(hours=6)).isoformat()
        ms = self.c.get("/api/matches", query_string={"from": frm, "to": to}).get_json()["matches"]
        self.assertEqual(len(ms), 2)

    def test_invalid_params(self):
        for qs in ("group=nope", "from=yesterday&to=2026-01-01T00:00:00Z", "limit=-3", "competition=abc",
                   "from=2026-01-10T00:00:00Z&to=2026-01-01T00:00:00Z"):
            with self.subTest(qs=qs):
                self.assertEqual(self.c.get(f"/api/matches?{qs}").status_code, 400)

    def test_match_detail_and_stream_never_expose_url(self):
        mid = self.c.get("/api/matches?group=live").get_json()["matches"][0]["id"]
        conn = connect(self.path)
        conn.execute("""INSERT INTO stream_sources (match_id, provider_name, authorized_stream_url,
                        authorization_reference, stream_type, availability_status)
                        VALUES (?, 'Licensed Broadcaster', 'https://private.example.test/secret.m3u8',
                                'AGR-1', 'HLS', 'ACTIVE')""", (mid,))
        conn.commit()
        conn.close()
        for path in (f"/api/matches/{mid}", f"/api/matches/{mid}/stream", "/api/matches?group=live", "/api/home"):
            body = self.c.get(path).get_data(as_text=True)
            self.assertNotIn("private.example.test", body, path)
        self.assertTrue(self.c.get(f"/api/matches/{mid}/stream").get_json()["available"])
        self.assertEqual(self.c.get("/api/matches/99999").status_code, 404)

    def test_status_does_not_leak_key(self):
        body = self.c.get("/api/status").get_data(as_text=True)
        self.assertNotIn('"test"', body)
        self.assertIn('"live_count":1', body.replace(" ", ""))

    def test_search(self):
        d = self.c.get("/api/search?q=alp").get_json()["results"]
        self.assertEqual(d["teams"][0]["name"], "Alpha FC")
        self.assertEqual(len(d["matches"]), 1)
        self.assertIsNone(self.c.get("/api/search?q=a").get_json()["results"])
        self.assertEqual(self.c.get("/api/search?q=%25%25").get_json()["results"]["teams"], [])  # LIKE wildcards escaped

    def test_competitions(self):
        comps = self.c.get("/api/competitions").get_json()["competitions"]
        self.assertEqual(comps[0]["name"], "Test League")
        self.assertEqual(comps[0]["season"], "2026/27")
        self.assertEqual(self.c.get(f"/api/competitions/{comps[0]['id']}").status_code, 200)

    def test_api_failure_falls_back_to_stored_data(self):
        self.sync.client = FakeClient(error=ApiError(NETWORK, "down"))
        start = (datetime.now(timezone.utc) + timedelta(days=20)).replace(hour=0, minute=0, second=0, microsecond=0)
        r = self.c.get("/api/matches", query_string={"from": start.isoformat(), "to": (start + timedelta(days=1)).isoformat()})
        self.assertEqual(r.status_code, 200)
        self.assertTrue(r.get_json()["meta"]["stale"])
        self.assertEqual(len(self.c.get("/api/matches").get_json()["matches"]), 4)  # DB data still served

    def test_spa_and_headers(self):
        for path in ("/", "/live", "/match/1", "/competitions/3"):
            r = self.c.get(path)
            self.assertEqual(r.status_code, 200, path)
            self.assertIn(b'<main id="main"', r.data)
        r = self.c.get("/api/health")
        self.assertIn("default-src 'self'", r.headers["Content-Security-Policy"])
        self.assertEqual(r.headers["X-Content-Type-Options"], "nosniff")
        self.assertEqual(self.c.get("/api/unknown").status_code, 404)
        with self.c.get("/static/js/app.js") as r:
            self.assertEqual(r.status_code, 200)


class SeededCompetitionTests(unittest.TestCase):
    def test_champions_league_and_copa_del_rey_listed_without_matches(self):
        app, path = make_app(FakeClient({"matches": []}), seed_competitions=True)
        try:
            comps = app.test_client().get("/api/competitions").get_json()["competitions"]
            by_code = {c["code"]: c for c in comps}
            self.assertEqual(by_code["CL"]["name"], "UEFA Champions League")
            self.assertEqual(by_code["CDR"]["name"], "Copa del Rey")
            self.assertTrue(by_code["CL"]["featured"] and by_code["CDR"]["featured"])
            # starting again doesn't duplicate them
            make_app.__globals__["create_app"](app.config["APP_CONFIG"], client=FakeClient({"matches": []}))
            conn = connect(path)
            try:
                self.assertEqual(conn.execute("SELECT COUNT(*) FROM competitions WHERE competition_code IN ('CL','CDR')")
                                 .fetchone()[0], 2)
            finally:
                conn.close()
        finally:
            cleanup_db(path)


class DatabaseDownTests(unittest.TestCase):
    def test_service_unavailable_when_db_fails(self):
        from app import create_app
        from app.config import Config
        import os
        import tempfile
        fd, blocker = tempfile.mkstemp()  # a file where the DB directory should be
        os.close(fd)
        try:
            cfg = Config.from_env(env_file=None, database_path=os.path.join(blocker, "football.db"), api_key="")
            app = create_app(cfg, client=FakeClient(configured=False))
            c = app.test_client()
            self.assertEqual(c.get("/api/health").status_code, 503)
            self.assertEqual(c.get("/api/home").status_code, 503)
        finally:
            os.unlink(blocker)


if __name__ == "__main__":
    unittest.main()
