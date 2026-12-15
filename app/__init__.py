"""Application factory: START APPLICATION (blueprint 1.1)."""
from __future__ import annotations

import logging
from datetime import timedelta

from flask import Flask, jsonify, redirect, request
from werkzeug.middleware.proxy_fix import ProxyFix

from . import security
from .cache import TTLCache
from .config import FRONTEND_DIR, Config
from .db import connect, init_db, utc_now
from .events import EventBroker
from .services import hls_fetcher, streams
from .services.espn import EspnClient, SupplementService
from .services.highlights import HighlightService
from .services.football_api import FootballDataClient
from .services.sync import SyncService, seed_competitions

log = logging.getLogger(__name__)

YOUTUBE_EMBED = "https://www.youtube-nocookie.com"
BASE_CSP = {
    "default-src": "'self'", "img-src": "'self' https: data:", "style-src": "'self'", "script-src": "'self'",
    "connect-src": "'self'", "media-src": "'self' blob:", "frame-src": YOUTUBE_EMBED, "object-src": "'none'",
    "frame-ancestors": "'none'", "base-uri": "'self'", "form-action": "'self'",
}


def build_csp(stream_origins: list[str]) -> str:
    """Authorised broadcaster origins (and YouTube's privacy-mode player for highlights) may be framed."""
    policy = dict(BASE_CSP)
    if stream_origins:
        extra = " ".join(stream_origins)
        policy["media-src"] += " " + extra
        policy["connect-src"] += " " + extra
        policy["frame-src"] = f"'self' {YOUTUBE_EMBED} {extra}"
    return "; ".join(f"{k} {v}" for k, v in policy.items())


def create_app(config: Config | None = None, client: FootballDataClient | None = None, prober=None,
               espn_client: EspnClient | None = None, highlight_opener=None) -> Flask:
    config = config or Config.from_env()
    app = Flask(__name__, static_folder=str(FRONTEND_DIR), static_url_path="/static")
    app.config["APP_CONFIG"] = config
    app.config.update(
        SECRET_KEY=config.secret_key,
        SESSION_COOKIE_HTTPONLY=True,
        SESSION_COOKIE_SAMESITE="Strict",
        SESSION_COOKIE_SECURE=config.cookie_secure,
        SESSION_COOKIE_NAME="fp_session",
        PERMANENT_SESSION_LIFETIME=timedelta(hours=config.session_hours),
        MAX_CONTENT_LENGTH=64 * 1024,
        JSON_SORT_KEYS=False,
    )
    app.json.sort_keys = False
    if config.trust_proxy_hops:
        app.wsgi_app = ProxyFix(app.wsgi_app, x_for=config.trust_proxy_hops, x_proto=config.trust_proxy_hops,
                                x_host=config.trust_proxy_hops)

    db_ok = True
    try:
        init_db(config.database_path)
        if config.seed_competitions:
            conn = connect(config.database_path)
            try:
                seed_competitions(conn, utc_now())
            finally:
                conn.close()
    except Exception:
        log.exception("Database initialisation failed - API will report service unavailable")
        db_ok = False

    cache = TTLCache()
    events = EventBroker(max_subscribers=config.max_live_clients)
    client = client or FootballDataClient(config.api_base_url, config.api_key, config.rate_limit_per_minute)
    sync = SyncService(config, client, cache, events)
    espn_client = espn_client or EspnClient(config.espn_base_url, enabled=config.espn_enabled)
    supplement = SupplementService(config, espn_client, sync, cache)
    highlights = HighlightService(config, cache, sync, opener=highlight_opener)
    app.extensions["football"] = {
        "sync": sync, "cache": cache, "events": events, "db_ok": db_ok, "supplement": supplement, "highlights": highlights,
        "prober": prober or streams.probe,
        "login_guard": security.LoginGuard(),
        "public_limiter": security.SlidingWindowLimiter(config.public_rate_limit_per_minute),
        "hls_sessions": hls_fetcher.HlsSessionStore(),
        "hls_fetcher": hls_fetcher.fetch_m3u8_headless,
        "hls_finder": hls_fetcher.find_808fubo_match_url,
        "scheduler_running": False,
    }

    from .routes import admin, api, web
    app.register_blueprint(api.bp)
    app.register_blueprint(admin.bp)
    app.register_blueprint(web.bp)

    def stream_origins() -> list[str]:
        cached = cache.get("csp:origins")
        if cached is not None:
            return cached
        origins: list[str] = []
        if db_ok:
            try:
                conn = connect(config.database_path)
                try:
                    origins = streams.active_origins(conn)
                finally:
                    conn.close()
            except Exception:
                log.exception("Could not load stream origins for the CSP")
        cache.set("csp:origins", origins, 60)
        return origins

    @app.before_request
    def _before():
        if config.force_https and not request.is_secure and request.path != "/api/health":
            return redirect(request.url.replace("http://", "https://", 1), code=301)
        if not db_ok and request.path.startswith("/api/") and request.path != "/api/health":
            return jsonify(error="Service temporarily unavailable"), 503
        if request.path.startswith("/api/") and request.path != "/api/health":
            wait = app.extensions["football"]["public_limiter"].hit(security.client_ip())
            if wait:
                resp = jsonify(error="Too many requests. Please slow down.")
                resp.status_code = 429
                resp.headers["Retry-After"] = str(int(wait) + 1)
                return resp

    @app.after_request
    def _security_headers(resp):
        csp = build_csp(stream_origins()) if request.path.startswith("/api/") is False else build_csp([])
        resp.headers.setdefault("Content-Security-Policy", csp)
        resp.headers.setdefault("X-Content-Type-Options", "nosniff")
        resp.headers.setdefault("Referrer-Policy", "strict-origin-when-cross-origin")
        resp.headers.setdefault("X-Frame-Options", "DENY")
        resp.headers.setdefault("Permissions-Policy", "camera=(), microphone=(), geolocation=(), payment=()")
        resp.headers.setdefault("Cross-Origin-Opener-Policy", "same-origin")
        if config.force_https or config.cookie_secure:
            resp.headers.setdefault("Strict-Transport-Security", "max-age=31536000; includeSubDomains")
        if request.path.startswith("/api/"):
            resp.headers.setdefault("Cache-Control", "no-store")
        elif request.path.startswith("/static/"):
            resp.headers["Cache-Control"] = "public, max-age=300"
        return resp

    @app.errorhandler(413)
    def _too_large(_exc):
        return jsonify(error="Request too large"), 413

    @app.errorhandler(500)
    def _server_error(_exc):
        if request.path.startswith("/api/"):
            return jsonify(error="Internal server error"), 500
        return "Internal server error", 500

    return app
