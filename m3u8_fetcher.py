#!/usr/bin/env python3
"""
m3u8_fetcher.py - open a web page in a real (headless) Chromium, let its player
load, and capture every HLS (.m3u8) URL it requests, including from nested
iframes, along with the Referer / Origin / User-Agent the player used.

Stream URLs like the one in your example carry short-lived auth tokens
(auth=..., _vis=..., etc.) generated per visit, so they can't be predicted -
you have to load the page and sniff what the player requests. That's what
this does.

Usage:
    python m3u8_fetcher.py <page-url>
    python m3u8_fetcher.py <page-url> --wait 30 --headful
    python m3u8_fetcher.py <page-url> --json out.json --first

Requires:
    pip install playwright
    python -m playwright install chromium
"""

import argparse
import json
import os
import re
import sys
import time
import urllib.request
from urllib.parse import urlparse

from playwright.sync_api import sync_playwright

M3U8_RE = re.compile(r"""https?://[^\s"'<>\\]+?\.m3u8(?:\?[^\s"'<>\\]*)?""", re.I)
HLS_TYPES = ("mpegurl", "vnd.apple.mpegurl")
PROFILE_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), ".m3u8_profile")
UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36")

# Selectors commonly used for "click to play" overlays.
PLAY_SELECTORS = [
    "button[aria-label*='play' i]", ".vjs-big-play-button", ".jw-display-icon-container",
    ".plyr__control--overlaid", ".play-button", ".btn-play", "#play", "video",
]


class Sniffer:
    def __init__(self):
        self.found = {}  # url -> info dict

    def add(self, url, headers=None, source="request"):
        url = url.replace("\\/", "/")
        if url in self.found:
            return
        headers = headers or {}
        info = {
            "url": url,
            "source": source,
            "referer": headers.get("referer"),
            "origin": headers.get("origin"),
            "user_agent": headers.get("user-agent", UA),
        }
        self.found[url] = info
        print(f"[+] {source}: {url}", flush=True)

    def on_request(self, req):
        if ".m3u8" in req.url.lower():
            self.add(req.url, req.headers, "request")

    def on_response(self, resp):
        try:
            ctype = (resp.headers.get("content-type") or "").lower()
            if any(t in ctype for t in HLS_TYPES):
                self.add(resp.url, resp.request.headers, "content-type")
                return
            # Look for m3u8 URLs embedded in HTML / JS / JSON bodies.
            if any(t in ctype for t in ("html", "javascript", "json", "text/plain")):
                body = resp.text()
                for m in M3U8_RE.findall(body):
                    self.add(m, {"referer": resp.url}, "embedded")
        except Exception:
            pass  # bodies of redirects / aborted requests aren't readable


def try_click_play(page):
    """Physically click the middle of the biggest player on the page.

    Ad scripts on streaming sites usually swallow the first click (it opens a
    pop-up), so this is called repeatedly until the player actually requests a
    stream. A real mouse click is used because synthetic element.click() calls
    don't count as a user gesture for many players.
    """
    try:
        box = page.evaluate("""() => {
            let best = null, area = 0;
            for (const el of document.querySelectorAll('iframe, video')) {
                const r = el.getBoundingClientRect();
                const a = r.width * r.height;
                if (r.width > 200 && r.height > 120 && a > area) { area = a; best = el; }
            }
            if (!best) return null;
            best.scrollIntoView({block: 'center'});
            const r = best.getBoundingClientRect();
            return {x: r.x + r.width / 2, y: r.y + r.height / 2};
        }""")
        if box:
            page.mouse.click(box["x"], box["y"])
            return
    except Exception:
        pass
    # Fallback: known play-button selectors in any frame.
    for frame in page.frames:
        for sel in PLAY_SELECTORS:
            try:
                el = frame.query_selector(sel)
                if el and el.is_visible():
                    el.click(timeout=1500)
                    return
            except Exception:
                pass


CAPTCHA_MARKERS = ("fit the puzzle", "drag the slider", "slide to verify",
                   "verify you are human", "captcha")


ENDED_MARKERS = ("stream has ended", "live has ended", "match has ended",
                 "not started yet", "will start soon")


def page_says(page, markers):
    """Return the first marker found in the visible text of any frame, else None."""
    for frame in page.frames:
        try:
            text = frame.evaluate("document.body ? document.body.innerText.toLowerCase() : ''")
            for m in markers:
                if m in text:
                    return m
        except Exception:
            pass
    return None


def captcha_visible(page):
    """True if any frame shows a human-verification puzzle."""
    return page_says(page, CAPTCHA_MARKERS) is not None


def verify(info, timeout=10):
    """Fetch the playlist with the captured headers and classify it."""
    hdrs = {"User-Agent": info["user_agent"]}
    if info.get("referer"):
        hdrs["Referer"] = info["referer"]
    if info.get("origin"):
        hdrs["Origin"] = info["origin"]
    try:
        req = urllib.request.Request(info["url"], headers=hdrs)
        with urllib.request.urlopen(req, timeout=timeout) as r:
            text = r.read(200_000).decode("utf-8", "replace")
        if not text.lstrip().startswith("#EXTM3U"):
            return "not-a-playlist"
        if "#EXT-X-STREAM-INF" in text:
            return f"master ({text.count('#EXT-X-STREAM-INF')} variants)"
        return "media playlist" + (" (live)" if "#EXT-X-ENDLIST" not in text else " (VOD)")
    except Exception as e:
        return f"error: {e.__class__.__name__}: {e}"


def player_commands(info):
    ref, org, ua = info.get("referer"), info.get("origin"), info["user_agent"]
    # ffmpeg/ffplay: use -user_agent/-referer so the command stays on one line
    # (ffmpeg adds the missing CRLF to a single -headers line itself).
    ff = f'-user_agent "{ua}"' + (f' -referer "{ref}"' if ref else "")         + (f' -headers "Origin: {org}"' if org else "")
    url = info["url"]
    cmds = {
        "ffplay": f'ffplay {ff} -i "{url}"',
        "ffmpeg (record)": f'ffmpeg {ff} -i "{url}" -c copy out.ts',
        "mpv": f'mpv --user-agent="{ua}"'
               + (f' --referrer="{ref}"' if ref else "")
               + (f' --http-header-fields="Origin: {org}"' if org else "")
               + f' "{url}"',
        "vlc": f'vlc "{url}" --http-user-agent="{ua}"'
               + (f' --http-referrer="{ref}"' if ref else ""),
    }
    return cmds


def run_session(p, args, sniffer, headless, solve_captcha=False):
    """Load the page, click the player until it streams. Returns 'ok' or 'captcha'."""
    ctx = p.chromium.launch_persistent_context(
        args.profile,
        headless=headless,
        user_agent=UA,
        viewport={"width": 1280, "height": 720},
        args=["--autoplay-policy=no-user-gesture-required",
              "--disable-blink-features=AutomationControlled"],
    )
    ctx.on("request", sniffer.on_request)
    ctx.on("response", sniffer.on_response)
    page = ctx.pages[0] if ctx.pages else ctx.new_page()
    if not args.allow_popups:
        # Streaming pages love ad pop-ups; close any new tab immediately.
        ctx.on("page", lambda pg: pg.close() if pg != page else None)

    def requested():
        return any(v["source"] != "embedded" for v in sniffer.found.values())

    print(f"[*] Loading {args.url}", flush=True)
    try:
        page.goto(args.url, wait_until="domcontentloaded", timeout=45_000)
    except Exception as e:
        print(f"[!] Page load issue ({e.__class__.__name__}); continuing to listen.")

    try:
        page.wait_for_timeout(5000)  # let the player iframe load
        if captcha_visible(page):
            if not solve_captcha:
                return "captcha"
            # Wait for the person to solve it in the window; don't click meanwhile.
            end = time.time() + args.captcha_timeout
            while captcha_visible(page) and not requested() and time.time() < end:
                page.wait_for_timeout(1000)
            if captcha_visible(page) and not requested():
                print("[-] CAPTCHA was not solved in time.")
                return "captcha"
            print("[*] CAPTCHA cleared, starting the player.", flush=True)
            page.wait_for_timeout(2000)

        ended = page_says(page, ENDED_MARKERS)
        if ended and not requested():
            print(f"[-] The player says the stream isn't live ('{ended}').")
            return "ok"

        deadline = time.time() + args.wait
        clicks = 0
        clicked_at = 0.0
        while time.time() < deadline:
            if args.first and requested():
                break
            if captcha_visible(page) and not requested():
                if not solve_captcha:
                    return "captcha"
                page.wait_for_timeout(1000)
                continue
            # Keep clicking (first click is often eaten by an ad) until it plays.
            if not requested() and clicks < 6 and time.time() - clicked_at > 4:
                try_click_play(page)
                clicks += 1
                clicked_at = time.time()
                print(f"[*] Clicked player (attempt {clicks})", flush=True)
            page.wait_for_timeout(500)
        return "ok"
    finally:
        ctx.close()


def main():
    ap = argparse.ArgumentParser(description="Capture .m3u8 stream URLs from a web page.")
    ap.add_argument("url", help="page that contains the video player")
    ap.add_argument("--wait", type=int, default=25, help="seconds to listen (default 25)")
    ap.add_argument("--headful", action="store_true", help="show the browser window")
    ap.add_argument("--first", action="store_true", help="stop as soon as one .m3u8 is found")
    ap.add_argument("--no-verify", action="store_true", help="don't re-fetch playlists to check them")
    ap.add_argument("--json", metavar="FILE", help="write results to a JSON file")
    ap.add_argument("--allow-popups", action="store_true",
                    help="keep pop-up tabs open (by default they're closed)")
    ap.add_argument("--no-gui", action="store_true",
                    help="never open a visible window (fail instead if a CAPTCHA appears)")
    ap.add_argument("--captcha-timeout", type=int, default=180,
                    help="seconds to wait for you to solve a CAPTCHA (default 180)")
    ap.add_argument("--profile", default=PROFILE_DIR,
                    help="browser profile folder, kept between runs (default: .m3u8_profile)")
    args = ap.parse_args()

    if not urlparse(args.url).scheme:
        args.url = "https://" + args.url

    sniffer = Sniffer()
    with sync_playwright() as p:
        outcome = run_session(p, args, sniffer, headless=not args.headful)
        if outcome == "captcha":
            if args.no_gui:
                print("[-] The site wants a CAPTCHA solved. Run without --no-gui to solve it yourself.")
                sys.exit(2)
            print("[!] The site is showing a CAPTCHA. Opening a browser window:")
            print(f"    solve the puzzle yourself there (waiting up to {args.captcha_timeout}s).", flush=True)
            run_session(p, args, sniffer, headless=False, solve_captcha=True)

    # Streams the player actually requested are the useful ones; list them first.
    order = {"request": 0, "content-type": 1, "embedded": 2}
    results = sorted(sniffer.found.values(), key=lambda v: order[v["source"]])
    if not results:
        print("\n[-] No .m3u8 found. Try --headful, a longer --wait, or the direct player/iframe URL.")
        sys.exit(1)

    print(f"\n=== {len(results)} stream(s) found ===")
    for i, info in enumerate(results, 1):
        if not args.no_verify:
            info["status"] = verify(info)
        info["commands"] = player_commands(info)
        print(f"\n[{i}] {info['url']}")
        if info.get("status"):
            print(f"    status : {info['status']}")
        print(f"    referer: {info.get('referer')}")
        print(f"    origin : {info.get('origin')}")
        for name, cmd in info["commands"].items():
            print(f"    {name}: {cmd}")

    if args.json:
        with open(args.json, "w", encoding="utf-8") as f:
            json.dump(results, f, indent=2)
        print(f"\n[*] Saved to {args.json}")


if __name__ == "__main__":
    main()
