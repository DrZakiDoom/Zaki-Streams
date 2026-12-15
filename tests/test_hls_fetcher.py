"""Tests for headless m3u8_fetcher integration and local HLS proxy."""
import io
import unittest
from datetime import datetime, timezone
from unittest import mock

from app.services import hls_fetcher

from .helpers import FakeClient, cleanup_db, make_app, make_match, sample_payload


class HlsFetcherTests(unittest.TestCase):
    def test_rewrite_playlist_rewrites_segments_and_uri_attributes(self):
        playlist = (
            "#EXTM3U\n"
            "#EXT-X-KEY:METHOD=AES-128,URI=\"key.bin\"\n"
            "#EXTINF:6.0,\n"
            "seg001.ts?token=abc\n"
            "#EXTINF:6.0,\n"
            "https://cdn.example.com/live/seg002.ts\n"
        )
        out = hls_fetcher.rewrite_playlist(playlist, "https://cdn.example.com/hls/master.m3u8", "k123")
        lines = out.splitlines()
        self.assertIn('/api/hls/k123/seg?u=', lines[1])
        self.assertIn('/api/hls/k123/seg?u=', lines[3])
        self.assertIn('/api/hls/k123/seg?u=', lines[5])
        decoded_key = hls_fetcher._b64_decode(lines[1].split("u=")[1].split('"')[0])
        self.assertEqual(decoded_key, "https://cdn.example.com/hls/key.bin")
        decoded_seg1 = hls_fetcher._b64_decode(lines[3].split("u=")[1])
        self.assertEqual(decoded_seg1, "https://cdn.example.com/hls/seg001.ts?token=abc")

    def test_fetch_m3u8_endpoint_and_proxy(self):
        app, db_path = make_app(client=FakeClient(sample_payload()))
        try:
            app.extensions["football"]["sync"].sync_fixture_window()
            app.extensions["football"]["hls_fetcher"] = lambda url: {
                "ok": True,
                "status": "media playlist (live)",
                "info": {
                    "url": "https://cdn.example.com/live/stream.m3u8?auth=xyz",
                    "referer": url,
                    "origin": "https://www.808fubo30.com",
                    "user_agent": "TestUA/1.0",
                },
            }
            c = app.test_client()
            match_id = c.get("/api/matches").get_json()["matches"][0]["id"]

            r = c.post(f"/api/matches/{match_id}/fetch-m3u8",
                       json={"url": "https://www.808fubo30.com/football/3047069-alhazm-vs-al-qadsiah.html"})
            self.assertEqual(r.status_code, 200)
            data = r.get_json()
            self.assertTrue(data["ok"])
            self.assertTrue(data["proxy_url"].startswith("/api/hls/"))

            fake_resp = mock.MagicMock()
            fake_resp.read.return_value = b"#EXTM3U\n#EXTINF:4.0,\nchunk1.ts\n"
            fake_resp.geturl.return_value = "https://cdn.example.com/live/stream.m3u8?auth=xyz"
            fake_resp.headers = {"Content-Type": "application/vnd.apple.mpegurl"}
            fake_resp.__enter__.return_value = fake_resp
            fake_resp.__exit__.return_value = False

            with mock.patch("urllib.request.urlopen", return_value=fake_resp) as m_open:
                pr = c.get(data["proxy_url"])
                self.assertEqual(pr.status_code, 200)
                self.assertIn(b"/api/hls/", pr.data)
                req_sent = m_open.call_args[0][0]
                self.assertEqual(req_sent.get_header("Referer"),
                                 "https://www.808fubo30.com/football/3047069-alhazm-vs-al-qadsiah.html")
                self.assertEqual(req_sent.get_header("Origin"), "https://www.808fubo30.com")
        finally:
            cleanup_db(db_path)

    def test_rejects_private_and_localhost_urls(self):
        app, db_path = make_app(client=FakeClient(sample_payload()))
        try:
            app.extensions["football"]["sync"].sync_fixture_window()
            c = app.test_client()
            match_id = c.get("/api/matches").get_json()["matches"][0]["id"]
            r = c.post(f"/api/matches/{match_id}/fetch-m3u8", json={"url": "http://127.0.0.1:5000/test"})
            self.assertEqual(r.status_code, 400)
        finally:
            cleanup_db(db_path)

    def test_auto_discovery_finds_match_and_falls_back_cleanly(self):
        links = [
            "https://www.808fubo30.com/football/3047069-alhazm-vs-al-qadsiah.html",
            "https://www.808fubo30.com/football/3047066-alahli-sfc-vs-alettifaq.html",
        ]
        found = hls_fetcher.find_808fubo_match_url("Al Hazem", "Al Qadsiah", links=links)
        self.assertEqual(found, links[0])
        self.assertIsNone(hls_fetcher.find_808fubo_match_url("Unknown FC", "Other FC", links=links))

        app, db_path = make_app(client=FakeClient(sample_payload()))
        try:
            app.extensions["football"]["sync"].sync_fixture_window()
            app.extensions["football"]["hls_finder"] = lambda *_args: links[0]
            app.extensions["football"]["hls_fetcher"] = lambda url: {
                "ok": True,
                "status": "media playlist (live)",
                "info": {"url": "https://cdn.example.com/live/a.m3u8", "referer": url, "user_agent": "UA"},
            }
            c = app.test_client()
            match_id = c.get("/api/matches").get_json()["matches"][0]["id"]
            r = c.post(f"/api/matches/{match_id}/fetch-m3u8", json={"auto": True})
            self.assertEqual(r.status_code, 200)
            self.assertEqual(r.get_json()["page_url"], links[0])

            app.extensions["football"]["hls_finder"] = lambda *_args: None
            r2 = c.post(f"/api/matches/{match_id}/fetch-m3u8", json={"auto": True})
            self.assertEqual(r2.status_code, 404)
            self.assertTrue(r2.get_json()["auto_failed"])
        finally:
            cleanup_db(db_path)


if __name__ == "__main__":
    unittest.main()
