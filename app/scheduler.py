"""Background update scheduler (blueprint 11.1 / 11.2).

One daemon thread. Jobs:
  * fixture window sync  - every FIXTURE_SYNC_HOURS (retries after 5 min on failure)
  * today's matches       - every LIVE_POLL_SECONDS while a match is live/imminent,
                            otherwise every IDLE_POLL_SECONDS
  * match details         - a few matches per run (live, about to start, just finished),
                            never waiting on the rate limit; hourly if the plan has no details
  * standings + scorers   - checked every minute; a competition is fetched when a match in it
                            has just finished, or every STANDINGS_VERIFY_HOURS otherwise
  * stream health checks  - every STREAM_CHECK_SECONDS for live/imminent matches; expired rights
                            are switched off automatically
  * ESPN details          - every 30s, for matches someone has open (each match is only
                            re-fetched when due: live every ESPN_LIVE_SECONDS)
  * overdue results       - every 10 min, final scores from ESPN for matches football-data.org still
                            shows as not started 2.5 h after kick-off (its cached copies can lag a day)
  * YouTube highlights   - every 15 min, official channels' feeds for matches finished in the last 3 days
  * cleanup + backup    - every 24 hours (old logs removed, database copied to instance/backups)
"""
from __future__ import annotations

import logging
import threading
import time

from .db import connect
from .services import site, streams
from .services.football_api import RATE_LIMIT, ApiError
from .services.sync import SyncService

log = logging.getLogger(__name__)


class Scheduler(threading.Thread):
    def __init__(self, sync: SyncService, clock=time.monotonic, prober=None, supplement=None, highlights=None):
        super().__init__(name="football-scheduler", daemon=True)
        self.sync = sync
        self.supplement = supplement  # ESPN details for matches being viewed
        self.next_supplement = clock() + 30
        self.next_overdue = clock() + 20
        self.next_espn_schedule = clock()
        self.next_espn_live = clock() + 30
        self.highlights = highlights  # YouTube highlights for recently finished matches
        self.next_highlights = clock() + 60
        self.config = sync.config
        self.stop_event = threading.Event()
        self._clock = clock
        self.prober = prober or streams.probe
        now = clock()
        self.next_streams = now + 30
        self.next_fixture = now
        self.next_live = now
        self.next_details = now + 20  # let the first fixture sync land first
        self.next_standings = now + 40
        self.next_cleanup = now + 86400

    def stop(self) -> None:
        self.stop_event.set()

    def _backoff(self, exc: Exception, default: float) -> float:
        if isinstance(exc, ApiError) and exc.kind == RATE_LIMIT and exc.retry_after:
            return max(exc.retry_after, 5)
        return default

    def tick(self) -> None:
        now = self._clock()
        if self.sync.client.configured:
            if now >= self.next_fixture:
                try:
                    self.sync.sync_fixture_window()
                    self.next_fixture = now + self.config.fixture_sync_hours * 3600
                    self.next_live = now + self.config.live_poll_seconds  # window already includes today
                except Exception as exc:
                    self.next_fixture = now + self._backoff(exc, 300)
            elif now >= self.next_live:
                try:
                    self.sync.sync_today()
                    delay = None
                except Exception as exc:
                    delay = self._backoff(exc, self.config.idle_poll_seconds)
                if delay is None:
                    fast = self.sync.needs_fast_polling()
                    delay = self.config.live_poll_seconds if fast else self.config.idle_poll_seconds
                self.next_live = self._clock() + delay
            if now >= self.next_details and now < self.next_fixture:
                try:
                    self.sync.sync_details_batch()
                except Exception:
                    log.exception("Detail sync batch failed")
                if self.sync.details_supported is False:
                    delay = 3600  # plan doesn't include details: just re-check hourly
                elif self.sync.needs_fast_polling():
                    delay = self.config.live_poll_seconds
                else:
                    delay = self.config.idle_poll_seconds
                self.next_details = self._clock() + delay
            if now >= self.next_standings and now < self.next_fixture:
                try:
                    self.sync.sync_standings_batch()
                except Exception:
                    log.exception("Standings sync batch failed")
                # stale tables (a match just finished) are picked up within a minute
                self.next_standings = self._clock() + 60
        if self.supplement is not None and self.supplement.enabled and now >= self.next_supplement:
            try:
                self.supplement.refresh_watched()
            except Exception:
                log.exception("ESPN refresh failed")
            self.next_supplement = self._clock() + 30
        if self.supplement is not None and self.supplement.enabled and now >= self.next_overdue:
            try:
                self.supplement.fix_overdue_results()
            except Exception:
                log.exception("Overdue result check failed")
            self.next_overdue = self._clock() + 600
        if self.supplement is not None and self.supplement.enabled:
            if now >= self.next_espn_schedule:
                try:
                    self.supplement.sync_schedule_window()
                    self.next_espn_schedule = now + self.config.fixture_sync_hours * 3600
                    self.next_espn_live = now + self.config.live_poll_seconds
                except Exception:
                    log.exception("ESPN schedule sync failed")
                    self.next_espn_schedule = now + 300
            elif now >= self.next_espn_live:
                try:
                    self.supplement.sync_schedule_today()
                except Exception:
                    log.exception("ESPN live schedule sync failed")
                fast = self.sync.needs_fast_polling()
                self.next_espn_live = self._clock() + (
                    self.config.live_poll_seconds if fast else self.config.idle_poll_seconds
                )
        if self.highlights is not None and self.highlights.enabled and now >= self.next_highlights:
            try:
                self.highlights.find()
            except Exception:
                log.exception("Highlight search failed")
            self.next_highlights = self._clock() + 900
        if now >= self.next_streams:
            try:
                conn = connect(self.config.database_path)
                try:
                    result = streams.check_streams(conn, prober=self.prober)
                    conn.commit()
                finally:
                    conn.close()
                if result["changed"] or result["expired"]:
                    self.sync.cache.invalidate_prefix("api:")
                    self.sync.cache.invalidate_prefix("csp:")
            except Exception:
                log.exception("Stream health check failed")
            self.next_streams = self._clock() + self.config.stream_check_seconds
        if now >= self.next_cleanup:
            removed = self.sync.cache.cleanup()
            try:
                self.sync.purge_old_logs()
            except Exception:
                log.exception("Log cleanup failed")
            if self.config.backup_keep:
                try:
                    site.create_backup(self.config.database_path, self.config.backup_keep)
                except Exception:
                    log.exception("Daily database backup failed")
            log.info("Cleanup: removed %d cache entries", removed)
            self.next_cleanup = now + 86400

    def run(self) -> None:
        if not self.sync.client.configured:
            log.warning("FOOTBALL_DATA_API_KEY not set: showing stored data only, no API sync.")
        log.info("Scheduler started")
        while not self.stop_event.is_set():
            try:
                self.tick()
            except Exception:
                log.exception("Scheduler tick failed")
            self.stop_event.wait(2)
