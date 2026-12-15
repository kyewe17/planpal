"""Demo data for PlanPal: three friends and one ready-to-share event.

Usage::

    python seed.py
    flask --app app seed-demo

The script is idempotent: running it again just reports what already exists.
"""

from __future__ import annotations

import secrets
from datetime import date, timedelta

from sqlalchemy import select

from extensions import db
from models import (
    STATE_MAYBE,
    STATE_YES,
    STATUS_OPEN,
    Availability,
    Event,
    EventParticipant,
    User,
    utcnow,
)

DEMO_PASSWORD = "planpal123"
DEMO_USERS = (
    ("alex", "Alex Rivera"),
    ("sam", "Sam Chen"),
    ("jordan", "Jordan Lee"),
)
DEMO_EVENT_TITLE = "Friday Night Ramen"
CODE_ALPHABET = "abcdefghjkmnpqrstuvwxyz23456789"


def _unique_code() -> str:
    """Eight-character join code that isn't used yet."""
    while True:
        code = "".join(secrets.choice(CODE_ALPHABET) for _ in range(8))
        if db.session.scalar(select(Event.id).where(Event.join_code == code)) is None:
            return code


def _availability_pattern(username: str, day: date) -> tuple[str, str] | None:
    """Deterministic, plausible answers so the demo heatmap looks alive."""
    weekday = day.weekday()  # 0 = Monday
    if username == "alex":
        if weekday in (0, 2, 4):
            return "evening", STATE_YES
        if weekday >= 5:
            return "afternoon", STATE_MAYBE
    elif username == "sam":
        if weekday >= 5:
            return "evening", STATE_YES
        if weekday in (1, 3):
            return "evening", STATE_MAYBE
    elif username == "jordan":
        if weekday in (4, 5):
            return "evening", STATE_YES
        if weekday == 6:
            return "afternoon", STATE_MAYBE
    return None


def seed_demo() -> dict:
    """Create demo users + one event inside the current app context."""
    created_users: list[str] = []
    users: dict[str, User] = {}

    for username, display_name in DEMO_USERS:
        user = db.session.scalar(select(User).where(User.username == username))
        if user is None:
            user = User(username=username, display_name=display_name)
            user.set_password(DEMO_PASSWORD)
            db.session.add(user)
            db.session.flush()
            created_users.append(username)
        users[username] = user

    event = db.session.scalar(select(Event).where(Event.title == DEMO_EVENT_TITLE))
    if event is None:
        start = date.today() + timedelta(days=1)
        event = Event(
            title=DEMO_EVENT_TITLE,
            description=(
                "Ramen, gyoza and a walk along the river afterwards. "
                "Pick every evening you could make and we'll lock the best one."
            ),
            location="Tonkotsu Lane - around 7pm",
            start_date=start,
            end_date=start + timedelta(days=13),
            time_slots=["morning", "afternoon", "evening"],
            join_code=_unique_code(),
            owner_id=users["alex"].id,
            status=STATUS_OPEN,
        )
        db.session.add(event)
        db.session.flush()

        for user in users.values():
            db.session.add(EventParticipant(event_id=event.id, user_id=user.id))
        db.session.flush()

        for username, user in users.items():
            for offset in range((event.end_date - event.start_date).days + 1):
                day = event.start_date + timedelta(days=offset)
                pattern = _availability_pattern(username, day)
                if pattern is not None:
                    slot, state = pattern
                    db.session.add(
                        Availability(
                            event_id=event.id,
                            user_id=user.id,
                            date=day,
                            slot=slot,
                            state=state,
                        )
                    )
            participant = db.session.get(EventParticipant, (event.id, user.id))
            if participant is not None:
                participant.last_responded_at = utcnow()

        db.session.commit()
        message = (
            f"Seeded demo event #{event.id} with {len(users)} participants "
            f"({', '.join(users)})."
        )
    else:
        db.session.commit()
        message = f"Demo event #{event.id} already exists - nothing to do."

    return {
        "event_id": event.id,
        "join_code": event.join_code,
        "created_users": created_users,
        "message": message,
    }


if __name__ == "__main__":  # pragma: no cover - manual helper
    from app import create_app

    application = create_app()
    with application.app_context():
        result = seed_demo()
        print(result["message"])
        print(f"Accounts: {', '.join(name for name, _ in DEMO_USERS)}")
        print(f"Password: {DEMO_PASSWORD}")
        print(f"Event:    http://127.0.0.1:5000/events/{result['event_id']}")
        print(f"Share:    http://127.0.0.1:5000/join/{result['join_code']}")
