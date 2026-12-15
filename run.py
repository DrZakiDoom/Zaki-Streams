"""Start Zaki Streams.

    python run.py          production server (Waitress), scheduler included
    python run.py --dev    Flask development server

Run ONE process only: the scheduler and the live-update broadcaster live inside it.
"""
import logging
import sys

from app import create_app
from app.config import Config
from app.scheduler import Scheduler

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
log = logging.getLogger("run")


def build():
    config = Config.from_env()
    app = create_app(config)
    if config.enable_scheduler and app.extensions["football"]["db_ok"]:
        ext = app.extensions["football"]
        Scheduler(ext["sync"], supplement=ext["supplement"], highlights=ext["highlights"]).start()
        app.extensions["football"]["scheduler_running"] = True
    return config, app


def main() -> None:
    config, app = build()
    if "--dev" in sys.argv:
        app.run(host=config.host, port=config.port, debug=False, use_reloader=False, threaded=True)
        return
    try:
        from waitress import serve
    except ImportError:
        log.warning("Waitress isn't installed (pip install -r requirements.txt): using the development server")
        app.run(host=config.host, port=config.port, debug=False, use_reloader=False, threaded=True)
        return
    # every open live-update connection holds one thread, so size the pool for them
    threads = config.max_live_clients + 16
    log.info("Serving on http://%s:%s with %d threads", config.host, config.port, threads)
    serve(app, host=config.host, port=config.port, threads=threads, channel_timeout=120,
          connection_limit=config.max_live_clients + 200, ident="football-platform",
          trusted_proxy=None, clear_untrusted_proxy_headers=False)


if __name__ == "__main__":
    main()
