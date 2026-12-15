"""PlanPal application factory and development entry point.

Run locally with either::

    python app.py
    flask --app app run --debug

The app uses an application factory so tests can build isolated instances.
"""

from __future__ import annotations

import hmac
import os
import secrets
from datetime import date, datetime

from flask import Flask, abort, g, render_template, request, session
from werkzeug.middleware.proxy_fix import ProxyFix

from config import Config
from extensions import db
from models import User, slot_label, utcnow


def generate_csrf_token() -> str:
    """Return this session's CSRF token, creating one if needed."""
    token = session.get("_csrf")
    if not token:
        token = secrets.token_urlsafe(32)
        session["_csrf"] = token
    return token


def format_long_date(value: date | None) -> str:
    """Format a date like ``Fri 16 Jan 2026`` (Windows-safe, no %-d)."""
    if not value:
        return ""
    return f"{value.strftime('%a')} {value.day} {value.strftime('%b %Y')}"


def format_short_date(value: date | None) -> str:
    """Format a date like ``16 Jan``."""
    if not value:
        return ""
    return f"{value.day} {value.strftime('%b')}"


def relative_time(value: datetime | None) -> str:
    """Render a past UTC timestamp as "just now", "12 min ago", "3 h ago"."""
    if not value:
        return ""
    seconds = (utcnow() - value).total_seconds()
    if seconds < 60:
        return "just now"
    minutes = int(seconds // 60)
    if minutes < 60:
        return f"{minutes} min ago"
    hours = minutes // 60
    if hours < 24:
        return f"{hours} h ago"
    days = hours // 24
    if days < 7:
        return f"{days} d ago"
    return format_short_date(value.date())


def create_app(test_config: dict | None = None) -> Flask:
    """Build and configure the Flask application."""
    app = Flask(__name__)
    app.config.from_object(Config)
    if test_config:
        app.config.update(test_config)

    # Railway (and most PaaS hosts) terminate TLS in front of the container.
    # Trusting one proxy hop keeps url_for(_external=True) share links on https
    # and makes request.is_secure accurate for Secure session cookies.
    app.wsgi_app = ProxyFix(app.wsgi_app, x_for=1, x_proto=1, x_host=1)

    db.init_app(app)

    # Blueprints are imported here to avoid circular imports at module load.
    from auth import auth_bp
    from events import events_bp

    app.register_blueprint(auth_bp)
    app.register_blueprint(events_bp)

    _register_security_hooks(app)
    _register_template_helpers(app)
    _register_error_pages(app)
    _register_ops_routes(app)
    _register_cli(app)

    with app.app_context():
        db.create_all()

    return app


def _register_security_hooks(app: Flask) -> None:
    """Load the signed-in user and enforce CSRF on every mutating request."""

    @app.before_request
    def load_current_user() -> None:
        g.user = None
        user_id = session.get("user_id")
        if user_id is not None:
            user = db.session.get(User, user_id)
            if user is None:
                session.pop("user_id", None)
            g.user = user

    @app.before_request
    def verify_csrf_token() -> None:
        if request.method not in {"POST", "PUT", "PATCH", "DELETE"}:
            return
        sent = (
            request.form.get("csrf_token")
            or request.headers.get("X-CSRF-Token")
            or ""
        )
        expected = session.get("_csrf", "")
        if not expected or not sent or not hmac.compare_digest(sent, expected):
            abort(
                400,
                description=(
                    "Your session token expired. Reload the page and try again."
                ),
            )


def _register_template_helpers(app: Flask) -> None:
    """Expose small formatting helpers to every template."""
    app.jinja_env.globals.update(
        csrf_token=generate_csrf_token,
        current_year=lambda: date.today().year,
        slot_label=slot_label,
    )
    app.jinja_env.filters["long_date"] = format_long_date
    app.jinja_env.filters["short_date"] = format_short_date
    app.jinja_env.filters["relative_time"] = relative_time


def _register_error_pages(app: Flask) -> None:
    """Friendly dark-theme error pages."""

    @app.errorhandler(400)
    def bad_request(error):
        return (
            render_template(
                "error.html",
                code=400,
                title="That didn't go through",
                message=getattr(error, "description", "The request was malformed."),
            ),
            400,
        )

    @app.errorhandler(403)
    def forbidden(error):
        return (
            render_template(
                "error.html",
                code=403,
                title="Not allowed",
                message=getattr(
                    error, "description", "You don't have access to that page."
                ),
            ),
            403,
        )

    @app.errorhandler(404)
    def not_found(error):
        return (
            render_template(
                "error.html",
                code=404,
                title="Page not found",
                message=getattr(
                    error, "description", "That link doesn't point anywhere."
                ),
            ),
            404,
        )


def _register_ops_routes(app: Flask) -> None:
    """Operational endpoints used by the hosting platform, not by friends."""

    @app.get("/health")
    def health():
        """Liveness probe for Railway: 200 without touching the database."""
        return {"status": "ok", "app": "planpal"}


def _register_cli(app: Flask) -> None:
    """`flask --app app seed-demo` creates demo users and an event."""

    @app.cli.command("seed-demo")
    def seed_demo_command() -> None:  # pragma: no cover - manual helper
        from seed import seed_demo

        summary = seed_demo()
        print(summary["message"])


if __name__ == "__main__":
    application = create_app()
    application.run(
        host=os.getenv("HOST", "127.0.0.1"),
        port=int(os.getenv("PORT", "5000")),
        debug=os.getenv("FLASK_DEBUG", "1") not in ("0", "false", "False"),
    )
