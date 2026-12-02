"""Shared route helpers for resolving the authenticated user session.

Centralizes the auth preamble that every protected endpoint repeated:
load the request's session and reject with 401 when no user is logged in.
"""

import secrets

from fastapi import HTTPException, Request
from sqlalchemy.orm import Session

from .config import settings
from .services.spotify_service import load_request_user_session


def require_user_session(db: Session, request: Request) -> dict:
    """Return the current user's session dict, or raise 401 if not logged in.

    Use this when the endpoint also needs the Spotify token (``session["token"]``);
    otherwise prefer ``require_user_id``.
    """
    session = load_request_user_session(db, request)
    if not session.get("user_id"):
        raise HTTPException(status_code=401, detail="User not logged in")
    return session


def require_user_id(db: Session, request: Request) -> str:
    """Return the current user's id, or raise 401 if not logged in."""
    return require_user_session(db, request)["user_id"]


def require_cron_secret(request: Request) -> None:
    """Reject the request with 401 unless it carries the configured cron secret."""
    expected = settings.CRON_SECRET or ""
    provided = request.headers.get("X-Cron-Secret", "")
    if not expected or not secrets.compare_digest(provided.encode(), expected.encode()):
        raise HTTPException(status_code=401, detail="Missing or invalid cron secret")
