"""Serves the single-page frontend for every client-side route."""
from flask import Blueprint, abort, current_app, send_from_directory

from ..config import FRONTEND_DIR

bp = Blueprint("web", __name__)


@bp.get("/")
@bp.get("/<path:path>")
def spa(path: str = ""):
    if path.startswith(("api/", "static/")):
        abort(404)
    response = send_from_directory(FRONTEND_DIR, "index.html")
    response.headers["Cache-Control"] = "no-cache"
    return response
