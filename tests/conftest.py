"""Shared fixtures for the PlanPal test suite."""

from __future__ import annotations

import secrets
from datetime import date, timedelta

import pytest
from sqlalchemy import select
from sqlalchemy.pool import StaticPool

from app import create_app
from extensions import db
from models import Event, EventParticipant, User

CSRF_TOKEN = "test-csrf-token"
TEST_PASSWORD = "planpal123"


def seed_csrf(test_client) -> None:
    """Give the test client a known CSRF token.

    The real app stores this token in the signed session; tests would otherwise
    have to scrape it out of rendered forms.
    """
    with test_client.session_transaction() as session:
        session["_csrf"] = CSRF_TOKEN


@pytest.fixture()
def app():
    """A fresh application with an in-memory database and an active context."""
    application = create_app(
        {
            "TESTING": True,
            "SECRET_KEY": "test-secret-key",
            "INVITE_CODE": "let-me-in",
            "SQLALCHEMY_DATABASE_URI": "sqlite://",
            "SQLALCHEMY_ENGINE_OPTIONS": {
                "connect_args": {"check_same_thread": False},
                "poolclass": StaticPool,
            },
        }
    )
    with application.app_context():
        db.create_all()
        yield application
        db.session.remove()
        db.drop_all()


@pytest.fixture()
def client(app):
    """Flask test client with a pre-seeded CSRF token."""
    test_client = app.test_client()
    seed_csrf(test_client)
    return test_client


@pytest.fixture()
def make_user(app):
    """Factory that inserts a user with a hashed password."""

    def _make(username: str = "alex", display_name: str | None = None, password: str = TEST_PASSWORD):
        user = User(
            username=username,
            display_name=display_name or username.title(),
        )
        user.set_password(password)
        db.session.add(user)
        db.session.commit()
        return user

    return _make


@pytest.fixture()
def login_as(client, make_user):
    """Sign a user in through the real login route (re-seeding CSRF after)."""

    def _login(username: str = "alex", password: str = TEST_PASSWORD):
        user = db.session.scalar(select(User).where(User.username == username))
        if user is None:
            user = make_user(username=username, password=password)
        response = client.post(
            "/login",
            data={
                "username": username,
                "password": password,
                "csrf_token": CSRF_TOKEN,
            },
        )
        seed_csrf(client)
        return response

    return _login


@pytest.fixture()
def make_event(app, make_user):
    """Factory that inserts an event plus the owner's participant row."""

    def _make(
        owner: User | None = None,
        title: str = "Game night",
        days: int = 4,
        slots: tuple[str, ...] = ("allday",),
        start: date | None = None,
        participants: tuple[User, ...] = (),
    ):
        owner = owner or make_user()
        start = start or date.today()
        event = Event(
            title=title,
            description="",
            location=None,
            start_date=start,
            end_date=start + timedelta(days=days - 1),
            time_slots=list(slots),
            join_code=secrets.token_hex(4),
            owner_id=owner.id,
            status="open",
        )
        db.session.add(event)
        db.session.flush()
        db.session.add(EventParticipant(event_id=event.id, user_id=owner.id))
        for user in participants:
            db.session.add(EventParticipant(event_id=event.id, user_id=user.id))
        db.session.commit()
        return event

    return _make
