"""Application configuration.

Values come from environment variables (optionally loaded from a local ``.env``
file) with friendly defaults so the app runs with zero configuration.
"""

from __future__ import annotations

import os
from datetime import timedelta
from pathlib import Path

from dotenv import load_dotenv

BASE_DIR = Path(__file__).resolve().parent
load_dotenv(BASE_DIR / ".env")


def _default_database_uri() -> str:
    """Return a SQLite URL inside ``./instance/`` (created on first use)."""
    instance_dir = BASE_DIR / "instance"
    instance_dir.mkdir(exist_ok=True)
    return f"sqlite:///{(instance_dir / 'planpal.db').as_posix()}"


class Config:
    """Default configuration used by :func:`app.create_app`."""

    APP_NAME = "PlanPal"

    # Sessions are signed with SECRET_KEY; override it in `.env` for any real use.
    SECRET_KEY = os.getenv("SECRET_KEY", "dev-only-secret-change-me")
    INVITE_CODE = (os.getenv("INVITE_CODE") or "planpal-friends").strip()

    SQLALCHEMY_DATABASE_URI = os.getenv("DATABASE_URL") or _default_database_uri()
    SQLALCHEMY_TRACK_MODIFICATIONS = False
    SQLALCHEMY_ENGINE_OPTIONS = (
        {"connect_args": {"check_same_thread": False}}
        if SQLALCHEMY_DATABASE_URI.startswith("sqlite")
        else {}
    )

    # Auth cookies: HttpOnly + Lax is enough for a same-origin, invite-only tool.
    # Set SESSION_COOKIE_SECURE=1 in production (e.g. on Railway) where the app
    # is only reachable over HTTPS; it stays off locally so `http://127.0.0.1`
    # keeps working.
    SESSION_COOKIE_HTTPONLY = True
    SESSION_COOKIE_SAMESITE = "Lax"
    SESSION_COOKIE_SECURE = os.getenv(
        "SESSION_COOKIE_SECURE", "0"
    ).strip().lower() in {"1", "true", "yes", "on"}
    PERMANENT_SESSION_LIFETIME = timedelta(days=30)

    # Small guardrails for a private group tool.
    MAX_CONTENT_LENGTH = 1024 * 1024  # 1 MB form posts
    MAX_EVENT_RANGE_DAYS = 120
    MAX_TITLE_LENGTH = 120
    MAX_DESCRIPTION_LENGTH = 2000
    MAX_LOCATION_LENGTH = 160
