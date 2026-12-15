"""Phases 7, 8, 10: authorised video, admin area and security."""
import re
import unittest

from app.db import connect
from app.security import LoginGuard, SlidingWindowLimiter, hash_password
from app.services import site, streams

from .helpers import FakeClient, cleanup_db, make_app, sample_payload

PASSWORD = "correct horse battery staple"  # TEST DATA only
STREAM_URL = "https://broadcaster.example/live/master.m3u8"  # fictional broadcaster


class Base(unittest.TestCase):
    overrides = {}

    def setUp(self):
        self.probes = []
        self.probe_result = (True, None)

        def prober(url):
            self.probes.append(url)
            return self.probe_result

        self.app, self.path = make_app(FakeClient(sample_payload()), prober=prober,
                                       country_header="CF-IPCountry", **self.overrides)
        self.app.extensions["football"]["sync"].sync_today()
        self.c = self.app.test_client()
        self.conn = connect(self.path)
        self.match_ids = {r["external_match_id"]: r["match_id"]
                          for r in self.conn.execute("SELECT match_id, external_match_id FROM matches")}
        self.live_id = self.match_ids[101]      # IN_PLAY
        self.sched_id = self.match_ids[102]     # TIMED
        self.done_id = self.match_ids[103]      # FINISHED

    def tearDown(self):
        self.conn.close()
        cleanup_db(self.path)

    def add_user(self, username="boss", role="admin"):
        self.conn.execute("INSERT INTO users (username, email, password_hash, role) VALUES (?, ?, ?, ?)",
                          (username, f"{username}@example.test", hash_password(PASSWORD), role))
        self.conn.commit()

    def csrf(self):
        self.c.get("/api/admin/me")
        cookie = self.c.get_cookie("csrf_token")
        return {"X-CSRF-Token": cookie.value if cookie else ""}

    def login(self, username="boss"):
        r = self.c.post("/api/admin/login", json={"username": username, "password": PASSWORD}, headers=self.csrf())
        self.assertEqual(r.status_code, 200, r.get_json())
        return self.csrf()

    def add_stream(self, match_id=None, **extra):
        cols = {"match_id": match_id or self.live_id, "provider_name": "Test Broadcaster",
                "authorized_stream_url": STREAM_URL, "authorization_reference": "LIC-TEST-1",
                "stream_type": "HLS", "availability_status": "ACTIVE", **extra}
        cur = self.conn.execute(f"INSERT INTO stream_sources ({', '.join(cols)}) VALUES ({', '.join('?' * len(cols))})",
                                list(cols.values()))
        self.conn.commit()
        return cur.lastrowid


class StreamTests(Base):
    def test_no_stream(self):
        d = self.c.get(f"/api/matches/{self.live_id}/stream").get_json()
        self.assertEqual((d["available"], d["reason"]), (False, "NO_AUTHORISED_STREAM"))
        r = self.c.post(f"/api/matches/{self.live_id}/stream/token", json={})
        self.assertEqual(r.status_code, 403)

    def test_token_flow_never_leaks_url(self):
        sid = self.add_stream()
        d = self.c.get(f"/api/matches/{self.live_id}/stream")
        self.assertTrue(d.get_json()["available"])
        self.assertNotIn(b"broadcaster.example", d.data)
        page = self.c.get(f"/api/matches/{self.live_id}")
        self.assertNotIn(b"broadcaster.example", page.data)
        t = self.c.post(f"/api/matches/{self.live_id}/stream/token", json={"stream_id": sid}).get_json()
        self.assertNotIn("broadcaster.example", str(t))
        r = self.c.get(t["url"])
        self.assertEqual(r.status_code, 302)
        self.assertEqual(r.headers["Location"], STREAM_URL)

    def test_bad_and_expired_tokens(self):
        self.add_stream()
        self.assertEqual(self.c.get("/api/play/not-a-token").status_code, 403)
        t = self.c.post(f"/api/matches/{self.live_id}/stream/token", json={}).get_json()
        cfg = self.app.config["APP_CONFIG"]
        with self.assertRaises(streams.StreamDenied) as ctx:
            streams.resolve_token(self.conn, t["token"], cfg.secret_key, -1, None)
        self.assertEqual(ctx.exception.code, "EXPIRED_TOKEN")

    def test_disabled_after_token_is_refused(self):
        sid = self.add_stream()
        t = self.c.post(f"/api/matches/{self.live_id}/stream/token", json={}).get_json()
        self.conn.execute("UPDATE stream_sources SET availability_status = 'DISABLED' WHERE stream_id = ?", (sid,))
        self.conn.commit()
        self.assertEqual(self.c.get(t["url"]).status_code, 410)

    def test_region_enforced(self):
        self.add_stream(region_restrictions='["GB", "IE"]')
        unknown = self.c.get(f"/api/matches/{self.live_id}/stream").get_json()
        self.assertEqual(unknown["reason"], "GEO_RESTRICTED")  # unknown country -> refused, never bypassed
        fr = self.c.get(f"/api/matches/{self.live_id}/stream", headers={"CF-IPCountry": "FR"}).get_json()
        self.assertEqual(fr["reason"], "GEO_RESTRICTED")
        gb = self.c.get(f"/api/matches/{self.live_id}/stream", headers={"CF-IPCountry": "GB"}).get_json()
        self.assertTrue(gb["available"])
        t = self.c.post(f"/api/matches/{self.live_id}/stream/token", json={}, headers={"CF-IPCountry": "GB"}).get_json()
        self.assertEqual(self.c.get(t["url"], headers={"CF-IPCountry": "FR"}).status_code, 403)
        self.assertEqual(self.c.get(t["url"], headers={"CF-IPCountry": "GB"}).status_code, 302)

    def test_expired_rights_and_kinds(self):
        self.add_stream(expires_at="2000-01-01T00:00:00Z")
        self.assertFalse(self.c.get(f"/api/matches/{self.live_id}/stream").get_json()["available"])
        self.add_stream(match_id=self.done_id)  # LIVE stream of a finished match: not shown
        self.assertEqual(self.c.get(f"/api/matches/{self.done_id}/stream").get_json()["kind"], "REPLAY")
        self.assertFalse(self.c.get(f"/api/matches/{self.done_id}/stream").get_json()["available"])
        self.add_stream(match_id=self.done_id, content_kind="REPLAY")
        self.assertTrue(self.c.get(f"/api/matches/{self.done_id}/stream").get_json()["available"])
        self.assertEqual(self.c.get(f"/api/matches/{self.sched_id}/stream").get_json()["reason"], "NOT_STARTED")

    def test_fallback_order_and_health_check(self):
        bad = self.add_stream(provider_name="Primary")
        good = self.add_stream(provider_name="Backup")
        self.probe_result = (False, "HTTP 503")
        result = streams.check_streams(self.conn, prober=lambda u: (False, "HTTP 503") if True else None)
        self.conn.commit()
        self.assertEqual(result["checked"], 2)
        # both failed: nothing playable
        self.assertFalse(self.c.get(f"/api/matches/{self.live_id}/stream").get_json()["available"])
        # backup recovers on the next check, primary keeps failing
        streams.check_streams(self.conn, prober=lambda u: (True, None))
        self.conn.execute("UPDATE stream_sources SET availability_status='UNAVAILABLE', failure_count=3 WHERE stream_id=?", (bad,))
        self.conn.commit()
        d = self.c.get(f"/api/matches/{self.live_id}/stream").get_json()
        self.assertEqual([s["id"] for s in d["sources"]], [good])

    def test_csp_allows_only_active_broadcasters(self):
        csp = self.c.get("/").headers["Content-Security-Policy"]
        # only YouTube's privacy-mode player (highlights) may be framed until a broadcaster is added
        self.assertIn("frame-src https://www.youtube-nocookie.com;", csp)
        self.add_stream()
        self.app.extensions["football"]["cache"].invalidate_prefix("csp:")
        csp = self.c.get("/").headers["Content-Security-Policy"]
        self.assertIn("https://broadcaster.example", csp)

    def test_url_validation(self):
        for bad in ("http://x.example/a.m3u8", "https://127.0.0.1/a", "https://10.0.0.5/a", "https://user:pw@x.example/",
                    "javascript:alert(1)", "https://localhost/a", "ftp://x.example/"):
            with self.assertRaises(ValueError, msg=bad):
                streams.validate_stream_url(bad, resolve=False)
        self.assertEqual(streams.validate_stream_url(STREAM_URL, resolve=False), STREAM_URL)


class AdminTests(Base):
    def test_requires_login(self):
        self.assertEqual(self.c.get("/api/admin/dashboard").status_code, 401)
        self.assertEqual(self.c.get("/api/admin/me").get_json()["user"], None)

    def test_login_needs_csrf_and_right_password(self):
        self.add_user()
        r = self.c.post("/api/admin/login", json={"username": "boss", "password": PASSWORD})
        self.assertEqual(r.status_code, 403)
        r = self.c.post("/api/admin/login", json={"username": "boss", "password": "wrong password!!"}, headers=self.csrf())
        self.assertEqual(r.status_code, 401)
        self.login()
        self.assertEqual(self.c.get("/api/admin/dashboard").status_code, 200)

    def test_lockout_after_failures(self):
        self.add_user()
        h = self.csrf()
        for _ in range(5):
            self.c.post("/api/admin/login", json={"username": "boss", "password": "nope nope nope"}, headers=h)
        r = self.c.post("/api/admin/login", json={"username": "boss", "password": PASSWORD}, headers=h)
        self.assertEqual(r.status_code, 429)

    def test_session_cookie_flags(self):
        self.add_user()
        self.login()
        cookie = self.c.get_cookie("fp_session")
        self.assertTrue(cookie.http_only)
        self.assertEqual(cookie.same_site, "Strict")

    def test_change_without_csrf_refused(self):
        self.add_user()
        self.login()
        r = self.c.post("/api/admin/sync", json={"job": "today"})
        self.assertEqual(r.status_code, 403)

    def test_stream_crud_and_audit(self):
        self.add_user()
        h = self.login()
        base = {"match_id": self.live_id, "provider": "Test Broadcaster", "authorization_reference": "LIC-1",
                "url": STREAM_URL, "type": "HLS", "status": "ACTIVE"}
        r = self.c.post("/api/admin/streams", json=base, headers=h)
        self.assertEqual(r.status_code, 400)  # must confirm the authorisation
        self.assertIn("authorised", r.get_json()["error"])
        r = self.c.post("/api/admin/streams", json={**base, "url": "https://10.1.1.1/x", "confirm_authorised": True}, headers=h)
        self.assertEqual(r.status_code, 400)
        r = self.c.post("/api/admin/streams", json={**base, "confirm_authorised": True, "regions": "gb, ie"}, headers=h)
        self.assertEqual(r.status_code, 201, r.get_json())
        s = r.get_json()["stream"]
        self.assertEqual(s["regions"], ["GB", "IE"])
        r = self.c.put(f"/api/admin/streams/{s['id']}", json={"status": "DISABLED"}, headers=h)
        self.assertEqual(r.get_json()["stream"]["status"], "DISABLED")
        r = self.c.post(f"/api/admin/streams/{s['id']}/check", headers=h)
        self.assertTrue(r.get_json()["ok"])
        self.assertEqual(self.probes, [STREAM_URL])
        self.assertEqual(self.c.delete(f"/api/admin/streams/{s['id']}", headers=h).status_code, 200)
        actions = [a["action"] for a in self.c.get("/api/admin/audit").get_json()["entries"]]
        for action in ("login", "stream_create", "stream_update", "stream_check", "stream_delete"):
            self.assertIn(action, actions)

    def test_editor_limits(self):
        self.add_user("ed", role="editor")
        h = self.login("ed")
        self.assertEqual(self.c.get("/api/admin/users").status_code, 403)
        self.assertEqual(self.c.put("/api/admin/settings", json={"website_name": "X"}, headers=h).status_code, 403)
        sid = self.add_stream()
        self.assertEqual(self.c.delete(f"/api/admin/streams/{sid}", headers=h).status_code, 403)

    def test_settings_apply_to_public_site(self):
        self.add_user()
        h = self.login()
        r = self.c.put("/api/admin/settings", json={"website_name": "Matchday Hub", "default_theme": "blue-bronze",
                                                     "featured_competitions": "tl, pl"}, headers=h)
        self.assertEqual(r.status_code, 200, r.get_json())
        cfg = self.c.get("/api/config").get_json()
        self.assertEqual((cfg["website_name"], cfg["default_theme"]), ("Matchday Hub", "blue-bronze"))
        self.assertEqual(cfg["featured_competitions"], ["TL", "PL"])
        bad = self.c.put("/api/admin/settings", json={"default_theme": "pink"}, headers=h)
        self.assertEqual(bad.status_code, 400)

    def test_user_management_and_session_revocation(self):
        self.add_user()
        h = self.login()
        r = self.c.post("/api/admin/users", json={"username": "editor1", "email": "ed@example.test",
                                                  "password": "short", "role": "editor"}, headers=h)
        self.assertEqual(r.status_code, 400)
        r = self.c.post("/api/admin/users", json={"username": "editor1", "email": "ed@example.test",
                                                  "password": PASSWORD, "role": "editor"}, headers=h)
        self.assertEqual(r.status_code, 201)
        ed_id = r.get_json()["id"]
        other = self.app.test_client()
        other.get("/api/admin/me")
        token = {"X-CSRF-Token": other.get_cookie("csrf_token").value}
        self.assertEqual(other.post("/api/admin/login", json={"username": "editor1", "password": PASSWORD},
                                    headers=token).status_code, 200)
        self.c.put(f"/api/admin/users/{ed_id}", json={"account_status": "disabled"}, headers=h)
        self.assertEqual(other.get("/api/admin/dashboard").status_code, 401)  # signed out immediately
        me_id = self.c.get("/api/admin/me").get_json()["user"]["user_id"]
        r = self.c.put(f"/api/admin/users/{me_id}", json={"role": "editor"}, headers=h)
        self.assertEqual(r.status_code, 400)

    def test_announcements_public(self):
        self.add_user()
        h = self.login()
        self.c.post("/api/admin/announcements", json={"title": "Server maintenance tonight"}, headers=h)
        self.c.post("/api/admin/announcements", json={"title": "Hidden", "is_active": False}, headers=h)
        titles = [a["title"] for a in self.c.get("/api/announcements").get_json()["announcements"]]
        self.assertEqual(titles, ["Server maintenance tonight"])

    def test_match_search(self):
        self.add_user()
        self.login()
        found = self.c.get("/api/admin/matches?q=Gamma").get_json()["matches"]
        self.assertTrue(found and all("Gamma" in (m["home"]["name"] + m["away"]["name"]) for m in found))
        self.assertEqual(self.c.get("/api/admin/matches?date=bad").status_code, 400)
        self.assertEqual(self.c.get("/api/admin/matches").status_code, 200)

    def test_competition_hide(self):
        self.add_user()
        h = self.login()
        comp = self.c.get("/api/admin/competitions").get_json()["competitions"][0]
        self.c.put(f"/api/admin/competitions/{comp['competition_id']}", json={"is_active": False}, headers=h)
        self.assertEqual(self.c.get("/api/admin/competitions").get_json()["competitions"][0]["is_active"], 0)

    def test_dashboard_and_backup(self):
        self.add_user()
        h = self.login()
        d = self.c.get("/api/admin/dashboard").get_json()
        self.assertEqual(d["counts"]["live"], 1)
        self.assertTrue(d["sync_logs"])
        self.assertNotIn("test", str(d["api"]).replace("latest", ""))  # API key never returned
        r = self.c.post("/api/admin/backup", headers=h)
        self.assertEqual(r.status_code, 201)
        self.assertTrue(re.fullmatch(r"football-\d{8}T\d{6}Z\.db", r.get_json()["backup"]))
        for b in site.list_backups(self.path):
            (site.backup_dir(self.path) / b["name"]).unlink()
        site.backup_dir(self.path).rmdir()


class SecurityUnitTests(unittest.TestCase):
    def test_sliding_window(self):
        now = [0.0]
        lim = SlidingWindowLimiter(3, 60, clock=lambda: now[0])
        self.assertEqual([lim.hit("a") for _ in range(3)], [0, 0, 0])
        self.assertGreater(lim.hit("a"), 0)
        self.assertEqual(lim.hit("b"), 0)
        now[0] = 61
        self.assertEqual(lim.hit("a"), 0)

    def test_login_guard(self):
        now = [0.0]
        g = LoginGuard(max_failures=2, lock_seconds=100, clock=lambda: now[0])
        g.failure("ip:1")
        self.assertEqual(g.locked_for("ip:1"), 0)
        g.failure("ip:1")
        self.assertGreater(g.locked_for("ip:1"), 0)
        now[0] = 101
        self.assertEqual(g.locked_for("ip:1"), 0)


class PublicRateLimitTests(Base):
    overrides = {"public_rate_limit_per_minute": 5}

    def test_public_api_rate_limited(self):
        codes = [self.c.get("/api/status").status_code for _ in range(7)]
        self.assertEqual(codes[:5], [200] * 5)
        self.assertEqual(codes[5], 429)
        self.assertEqual(self.c.get("/api/health").status_code, 200)  # health checks never limited


if __name__ == "__main__":
    unittest.main()
