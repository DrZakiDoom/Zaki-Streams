"""YouTube highlights: title matching, feed search, the public API and the admin tools. TEST DATA only."""
import io
import unittest
from datetime import datetime, timedelta, timezone
from unittest import mock

from app.db import connect
from app.security import hash_password
from app.services import highlights
from app.services.highlights import CHANNELS, title_matches, youtube_id

from .helpers import FakeClient, cleanup_db, iso, make_app, sample_payload, youtube_feed

PASSWORD = "correct horse battery staple"  # TEST DATA only
MATCH = {"home_name": "Beta FC", "home_short": "Beta", "away_name": "Gamma FC", "away_short": "Gamma",
         "home_score": 2, "away_score": 2}


class TitleTests(unittest.TestCase):
    def test_matching_titles(self):
        for title in ("Beta 2-2 Gamma | Highlights", "BETA - GAMMA | HIGHLIGHTS | Test League 2026/27",
                      "Gamma vs. Beta: Extended Highlights", "BETA FC 2 - 2 GAMMA | RESUMEN"):
            self.assertTrue(title_matches(title, MATCH), title)

    def test_rejected_titles(self):
        for title in ("Beta v Gamma | Press conference",            # not highlights
                      "Beta 3-1 Delta | Highlights",                 # other team
                      "Beta 1-0 Gamma | Highlights",                 # other meeting (score differs)
                      "Every goal from matchweek 15 | Highlights"):  # neither team
            self.assertFalse(title_matches(title, MATCH), title)

    def test_distinctive_word_of_team_name(self):
        m = dict(MATCH, home_name="Bayer 04 Leverkusen", home_short="Leverkusen",
                 away_name="SV Werder Bremen", away_short="Werder Bremen", home_score=1, away_score=0)
        self.assertTrue(title_matches("Leverkusen - Bremen | Highlights | Matchday 13", m))

    def test_league_channel_titles_without_the_word_highlights(self):
        title = "BETA FC - GAMMA FC (2-2) | Week 14 - Test League"
        self.assertFalse(title_matches(title, MATCH))                      # broadcaster: needs "highlights"
        self.assertTrue(title_matches(title, MATCH, league_channel=True))  # league's own channel, right score
        self.assertFalse(title_matches("BETA - GAMMA | Press conference", MATCH, league_channel=True))  # no score
        self.assertFalse(title_matches("BETA - GAMMA (1-0) | Week 3", MATCH, league_channel=True))      # wrong score

    def test_nicknames(self):
        m = dict(MATCH, home_name="Hull City AFC", home_short="Hull City", away_name="Tottenham Hotspur FC",
                 away_short="Tottenham", home_score=2, away_score=0)
        self.assertTrue(title_matches("Hull 2-0 Spurs | Premier League Highlights", m))

    def test_youtube_id(self):
        vid = "AbCdEfGhIj0"
        for url in (vid, f"https://www.youtube.com/watch?v={vid}&t=10", f"https://youtu.be/{vid}",
                    f"https://m.youtube.com/shorts/{vid}", f"https://www.youtube-nocookie.com/embed/{vid}"):
            self.assertEqual(youtube_id(url), vid, url)
        for bad in ("https://evil.example/watch?v=AbCdEfGhIj0", "javascript:alert(1)", "https://youtu.be/short",
                    "", "https://www.youtube.com/watch?v=<script>xx"):
            self.assertIsNone(youtube_id(bad), bad)


class FakeOpener:
    """Serves TEST DATA feeds by channel id; counts requests."""

    def __init__(self, feeds, regions=None):
        self.feeds = feeds  # channel key -> list of (video_id, title, published)
        self.regions = regions or {}  # video id -> countries it's available in (default: PK and US)
        self.calls = []

    def __call__(self, req, timeout=None):
        url = req.full_url
        self.calls.append(url)
        if "/watch?v=" in url:
            vid = url.split("v=", 1)[1].split("&")[0]
            countries = ",".join(f'"{c}"' for c in self.regions.get(vid, ["PK", "US"]))
            return io.BytesIO(('{"playabilityStatus":{"status":"OK"},'
                               f'"availableCountries":[{countries}]}}').encode())
        for key, (_, cid) in CHANNELS.items():
            if url.endswith(cid):
                return io.BytesIO(youtube_feed(self.feeds.get(key, [])))
        raise AssertionError(f"unexpected URL {url}")


class FlowTests(unittest.TestCase):
    def setUp(self):
        patcher = mock.patch.dict(highlights.COMPETITION_CHANNELS, {"TL": ["seriea", "skysports"]})
        patcher.start()
        self.addCleanup(patcher.stop)
        now = datetime.now(timezone.utc)
        after = iso(now - timedelta(hours=20))  # match 103 kicked off a day ago
        self.opener = FakeOpener({
            "seriea": [("AAAAAAAAAA1", "Beta v Gamma | Press conference", after),
                       ("AAAAAAAAAA2", "BETA-GAMMA 2-2 | HIGHLIGHTS | Test League", after),
                       ("AAAAAAAAAA3", "Beta 1-0 Gamma | Highlights", iso(now - timedelta(days=30)))],
            "skysports": [("BBBBBBBBBB1", "Beta 2-2 Gamma | Test League Highlights", after)],
        })
        self.app, self.path = make_app(FakeClient(sample_payload()), highlight_opener=self.opener)
        self.app.extensions["football"]["sync"].sync_today()
        self.c = self.app.test_client()
        conn = connect(self.path)
        ids = {r[1]: r[0] for r in conn.execute("SELECT match_id, external_match_id FROM matches")}
        conn.execute("INSERT INTO users (username, email, password_hash, role) VALUES ('boss', 'boss@example.test', ?, 'admin')",
                     (hash_password(PASSWORD),))
        conn.commit()
        conn.close()
        self.done_id, self.live_id = ids[103], ids[101]
        self.service = self.app.extensions["football"]["highlights"]

    def tearDown(self):
        cleanup_db(self.path)

    def details(self, match_id):
        return self.c.get(f"/api/matches/{match_id}/details").get_json()

    def test_finished_match_gets_official_highlights(self):
        hl = self.details(self.done_id)["highlights"]
        self.assertEqual([h["video_id"] for h in hl], ["AAAAAAAAAA2", "BBBBBBBBBB1"])  # league channel first
        self.assertEqual(hl[0]["channel"], "Serie A")
        self.assertEqual(hl[0]["url"], "https://www.youtube.com/watch?v=AAAAAAAAAA2")
        # feeds are cached: opening the page again doesn't fetch them again
        calls = len(self.opener.calls)
        self.details(self.done_id)
        self.assertEqual(len(self.opener.calls), calls)

    def test_video_not_available_in_pakistan_is_skipped(self):
        self.opener.regions["BBBBBBBBBB1"] = ["US", "PR"]
        hl = self.details(self.done_id)["highlights"]
        self.assertEqual([h["video_id"] for h in hl], ["AAAAAAAAAA2"])

    def test_available_countries_parsing(self):
        self.assertEqual(highlights.available_countries('x"availableCountries":["PK","US"]y'), {"PK", "US"})
        self.assertIsNone(highlights.available_countries("no list here"))

    def test_live_match_is_not_searched(self):
        self.assertEqual(self.details(self.live_id)["highlights"], [])
        self.assertEqual(self.opener.calls, [])

    def test_csp_allows_only_youtube_privacy_player(self):
        csp = self.c.get("/").headers["Content-Security-Policy"]
        self.assertIn("frame-src https://www.youtube-nocookie.com", csp)
        self.assertNotIn("https://www.youtube.com", csp)

    def login(self):
        self.c.get("/api/admin/me")
        h = {"X-CSRF-Token": self.c.get_cookie("csrf_token").value}
        self.assertEqual(self.c.post("/api/admin/login", json={"username": "boss", "password": PASSWORD},
                                     headers=h).status_code, 200)
        return {"X-CSRF-Token": self.c.get_cookie("csrf_token").value}

    def test_admin_add_remove_and_search(self):
        self.assertEqual(self.c.get("/api/admin/highlights").status_code, 401)
        h = self.login()
        r = self.c.post("/api/admin/highlights", json={"match_id": self.live_id, "url": "https://evil.example/x"}, headers=h)
        self.assertEqual(r.status_code, 400)
        r = self.c.post("/api/admin/highlights", json={"match_id": self.live_id, "url": "https://youtu.be/CCCCCCCCCC1",
                                                       "title": "Alpha v Beta highlights"}, headers=h)
        self.assertEqual(r.status_code, 201, r.get_json())
        self.assertEqual([x["video_id"] for x in self.details(self.live_id)["highlights"]], ["CCCCCCCCCC1"])

        r = self.c.post("/api/admin/highlights/find", headers=h).get_json()
        self.assertEqual(r["found"], 2)
        listed = self.c.get("/api/admin/highlights").get_json()["highlights"]
        wrong = next(x for x in listed if x["video_id"] == "BBBBBBBBBB1")
        self.assertEqual(self.c.put(f"/api/admin/highlights/{wrong['id']}", json={"hidden": True}, headers=h).status_code, 200)
        self.assertEqual([x["video_id"] for x in self.details(self.done_id)["highlights"]], ["AAAAAAAAAA2"])
        # a removed video is not added again by the next search
        self.service.cache.invalidate_prefix("yt:")
        self.service.find()
        self.assertEqual([x["video_id"] for x in self.details(self.done_id)["highlights"]], ["AAAAAAAAAA2"])
        conn = connect(self.path)
        try:
            actions = [a[0] for a in conn.execute("SELECT action FROM admin_audit_log ORDER BY audit_id")]
        finally:
            conn.close()
        self.assertIn("highlight_add", actions)
        self.assertIn("highlight_hide", actions)

    def test_feed_failure_is_reported_not_raised(self):
        def broken(req, timeout=None):
            raise OSError("network down")
        self.service._opener = broken
        self.assertEqual(self.service.find(), 0)
        self.assertIn("network down", self.service.status()["last_error"])
        self.assertEqual(self.details(self.done_id)["highlights"], [])


if __name__ == "__main__":
    unittest.main()
