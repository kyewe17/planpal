"""Authentication blueprint: invite-code signup, sign-in and sign-out.

There is deliberately no public signup: creating an account requires the
``INVITE_CODE`` from the server's environment.
"""

from __future__ import annotations

import re
from functools import wraps

from flask import (
    Blueprint,
    current_app,
    flash,
    g,
    redirect,
    render_template,
    request,
    session,
    url_for,
)
from sqlalchemy import select

from extensions import db
from models import User

auth_bp = Blueprint("auth", __name__)

USERNAME_RE = re.compile(r"^[a-z0-9_.-]{3,24}$")
MIN_PASSWORD_LENGTH = 8


def safe_next(default_endpoint: str = "events.index") -> str:
    """Return a safe local path from ``?next=`` or the default endpoint URL."""
    target = request.values.get("next") or ""
    if target.startswith("/") and not target.startswith("//"):
        return target
    return url_for(default_endpoint)


def login_required(view):
    """Redirect anonymous visitors to sign-in, remembering where they were going."""

    @wraps(view)
    def wrapped(*args, **kwargs):
        if g.user is None:
            flash("Sign in to continue.", "info")
            target = request.path if request.method != "GET" else request.full_path
            return redirect(url_for("auth.login", next=target))
        return view(*args, **kwargs)

    return wrapped


def _sign_in(user: User) -> None:
    """Start a fresh 30-day session for ``user``."""
    session.clear()
    session["user_id"] = user.id
    session.permanent = True


@auth_bp.route("/register", methods=["GET", "POST"])
def register():
    """Create an account. Requires the shared invite code."""
    if g.user is not None:
        return redirect(url_for("events.index"))
    if request.method != "POST":
        return render_template("register.html", form={}, next_url=request.args.get("next", ""))

    form = request.form
    username = (form.get("username") or "").strip().lower()
    display_name = (form.get("display_name") or "").strip() or username.title()
    password = form.get("password") or ""
    confirm = form.get("confirm_password") or ""
    invite_code = (form.get("invite_code") or "").strip()

    errors: list[str] = []
    if invite_code != current_app.config["INVITE_CODE"]:
        errors.append("That invite code doesn't match. Ask the person who invited you.")
    if not USERNAME_RE.match(username):
        errors.append(
            "Username must be 3-24 characters using letters, numbers, dots, dashes or underscores."
        )
    if len(display_name) > 60:
        errors.append("Display name must be 60 characters or fewer.")
    if len(password) < MIN_PASSWORD_LENGTH:
        errors.append(f"Password must be at least {MIN_PASSWORD_LENGTH} characters.")
    if password != confirm:
        errors.append("The two passwords don't match.")
    if not errors:
        existing = db.session.scalar(select(User).where(User.username == username))
        if existing is not None:
            errors.append("That username is already taken.")

    if errors:
        for message in errors:
            flash(message, "error")
        return (
            render_template(
                "register.html", form=form, next_url=form.get("next", "")
            ),
            400,
        )

    user = User(username=username, display_name=display_name)
    user.set_password(password)
    db.session.add(user)
    db.session.commit()

    _sign_in(user)
    flash(f"Welcome to PlanPal, {user.display_name}!", "success")
    return redirect(safe_next())


@auth_bp.route("/login", methods=["GET", "POST"])
def login():
    """Sign in with username + password."""
    if g.user is not None:
        return redirect(url_for("events.index"))
    if request.method != "POST":
        return render_template("login.html", form={}, next_url=request.args.get("next", ""))

    form = request.form
    username = (form.get("username") or "").strip().lower()
    password = form.get("password") or ""

    user = db.session.scalar(select(User).where(User.username == username))
    if user is None or not user.check_password(password):
        flash("Username or password is incorrect.", "error")
        return (
            render_template("login.html", form=form, next_url=form.get("next", "")),
            401,
        )

    _sign_in(user)
    flash(f"Welcome back, {user.display_name}.", "success")
    return redirect(safe_next())


@auth_bp.post("/logout")
def logout():
    """Clear the session and return to the landing page."""
    session.clear()
    flash("You're signed out. See you soon!", "info")
    return redirect(url_for("events.index"))
