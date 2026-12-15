"""Database models and shared constants for PlanPal.

Schema overview
---------------
``users``              private accounts created with the shared invite code
``events``             a poll created by one friend (the host)
``event_participants`` who belongs to which event
``availabilities``     one row per (event, user, date, slot) the user answered

Design note: "unavailable" is stored as *the absence of a row*. Deleting the
row when someone toggles a slot off keeps the heatmap maths trivial and the
table small. The HTTP layer still accepts a ``no`` state and normalises it to
a delete, so the API matches the documented yes/maybe/no contract.
"""

from __future__ import annotations

from datetime import UTC, date, datetime, timedelta

from sqlalchemy import (
    JSON,
    Date,
    DateTime,
    ForeignKey,
    String,
    Text,
    UniqueConstraint,
)
from sqlalchemy.orm import Mapped, mapped_column, relationship
from werkzeug.security import check_password_hash, generate_password_hash

from extensions import db

# --------------------------------------------------------------------------- #
# Constants shared by models, routes, tests and templates
# --------------------------------------------------------------------------- #
SLOT_ALL_DAY = "allday"

SLOT_LABELS: dict[str, str] = {
    SLOT_ALL_DAY: "All day",
    "morning": "Morning",
    "afternoon": "Afternoon",
    "evening": "Evening",
}
SLOT_SHORT: dict[str, str] = {
    SLOT_ALL_DAY: "All day",
    "morning": "AM",
    "afternoon": "PM",
    "evening": "EVE",
}
SLOT_ORDER: tuple[str, ...] = tuple(SLOT_LABELS)

#: Presets offered on the create/edit form, stored on the event as a JSON list.
TIME_SLOT_PRESETS: dict[str, tuple[str, ...]] = {
    "allday": (SLOT_ALL_DAY,),
    "parts": ("morning", "afternoon", "evening"),
}

STATE_YES = "yes"
STATE_MAYBE = "maybe"
STATE_NO = "no"
ACTIVE_STATES: tuple[str, ...] = (STATE_YES, STATE_MAYBE)

STATUS_OPEN = "open"
STATUS_CLOSED = "closed"


def slot_label(slot: str) -> str:
    """Return a human readable label for a stored time-slot key."""
    return SLOT_LABELS.get(slot, slot.replace("_", " ").title())


def slot_short(slot: str) -> str:
    """Return the compact calendar label for a stored time-slot key."""
    return SLOT_SHORT.get(slot, slot_label(slot))


def utcnow() -> datetime:
    """Return a naive UTC timestamp (SQLite stores datetimes without a zone)."""
    return datetime.now(UTC).replace(tzinfo=None)


class User(db.Model):
    """A friend with a local account. There is no public signup."""

    __tablename__ = "users"

    id: Mapped[int] = mapped_column(primary_key=True)
    username: Mapped[str] = mapped_column(String(32), unique=True, index=True)
    display_name: Mapped[str] = mapped_column(String(60))
    password_hash: Mapped[str] = mapped_column(String(255))
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)

    owned_events: Mapped[list[Event]] = relationship(
        back_populates="owner", cascade="all, delete-orphan"
    )
    participations: Mapped[list[EventParticipant]] = relationship(
        back_populates="user", cascade="all, delete-orphan"
    )
    availabilities: Mapped[list[Availability]] = relationship(
        back_populates="user", cascade="all, delete-orphan"
    )

    def set_password(self, password: str) -> None:
        """Hash and store ``password`` (PBKDF2-SHA256 via Werkzeug)."""
        self.password_hash = generate_password_hash(password)

    def check_password(self, password: str) -> bool:
        """Return True when ``password`` matches the stored hash."""
        return check_password_hash(self.password_hash, password)

    @property
    def initials(self) -> str:
        """Two letters for avatar chips, e.g. "Sam Chen" -> "SC"."""
        parts = [part for part in self.display_name.split() if part]
        if len(parts) >= 2:
            return (parts[0][0] + parts[1][0]).upper()
        return (self.display_name[:2] or self.username[:2]).upper()

    def __repr__(self) -> str:  # pragma: no cover - debugging helper
        return f"<User {self.username}>"


class Event(db.Model):
    """A poll: a date range with one or more time slots to fill in."""

    __tablename__ = "events"

    id: Mapped[int] = mapped_column(primary_key=True)
    title: Mapped[str] = mapped_column(String(120))
    description: Mapped[str] = mapped_column(Text, default="")
    location: Mapped[str | None] = mapped_column(String(160), nullable=True)
    start_date: Mapped[date] = mapped_column(Date)
    end_date: Mapped[date] = mapped_column(Date)
    time_slots: Mapped[list[str]] = mapped_column(
        JSON, default=lambda: [SLOT_ALL_DAY]
    )
    join_code: Mapped[str] = mapped_column(String(16), unique=True, index=True)
    owner_id: Mapped[int] = mapped_column(
        ForeignKey("users.id", ondelete="CASCADE"), index=True
    )
    status: Mapped[str] = mapped_column(String(16), default=STATUS_OPEN)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
    closed_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)

    owner: Mapped[User] = relationship(back_populates="owned_events")
    participants: Mapped[list[EventParticipant]] = relationship(
        back_populates="event",
        cascade="all, delete-orphan",
        order_by="EventParticipant.joined_at",
    )
    availabilities: Mapped[list[Availability]] = relationship(
        back_populates="event", cascade="all, delete-orphan"
    )

    @property
    def is_open(self) -> bool:
        """True while participants may change their availability."""
        return self.status == STATUS_OPEN

    @property
    def slot_list(self) -> list[str]:
        """Validated slot keys for this event (never empty)."""
        stored = [slot for slot in (self.time_slots or []) if slot in SLOT_LABELS]
        return stored or [SLOT_ALL_DAY]

    @property
    def date_span(self) -> list[date]:
        """Every date between ``start_date`` and ``end_date``, inclusive."""
        days = (self.end_date - self.start_date).days + 1
        return [self.start_date + timedelta(days=offset) for offset in range(max(days, 1))]

    def participant_for(self, user_id: int) -> EventParticipant | None:
        """Return this user's participant row, if they joined."""
        return next((p for p in self.participants if p.user_id == user_id), None)

    def __repr__(self) -> str:  # pragma: no cover - debugging helper
        return f"<Event {self.id} {self.title!r}>"


class EventParticipant(db.Model):
    """Membership row connecting a user to an event."""

    __tablename__ = "event_participants"

    event_id: Mapped[int] = mapped_column(
        ForeignKey("events.id", ondelete="CASCADE"), primary_key=True
    )
    user_id: Mapped[int] = mapped_column(
        ForeignKey("users.id", ondelete="CASCADE"), primary_key=True
    )
    joined_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
    last_responded_at: Mapped[datetime | None] = mapped_column(
        DateTime, nullable=True
    )

    event: Mapped[Event] = relationship(back_populates="participants")
    user: Mapped[User] = relationship(back_populates="participations")

    @property
    def has_responded(self) -> bool:
        """True once the participant has saved availability at least once."""
        return self.last_responded_at is not None


class Availability(db.Model):
    """One friend's answer for one date + time slot.

    ``state`` is ``yes`` or ``maybe``; a missing row means "unavailable".
    """

    __tablename__ = "availabilities"
    __table_args__ = (
        UniqueConstraint(
            "event_id",
            "user_id",
            "date",
            "slot",
            name="uq_availability_event_user_date_slot",
        ),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    event_id: Mapped[int] = mapped_column(
        ForeignKey("events.id", ondelete="CASCADE"), index=True
    )
    user_id: Mapped[int] = mapped_column(
        ForeignKey("users.id", ondelete="CASCADE"), index=True
    )
    date: Mapped[date] = mapped_column(Date)
    slot: Mapped[str] = mapped_column(String(16))
    state: Mapped[str] = mapped_column(String(8))
    updated_at: Mapped[datetime] = mapped_column(
        DateTime, default=utcnow, onupdate=utcnow
    )

    event: Mapped[Event] = relationship(back_populates="availabilities")
    user: Mapped[User] = relationship(back_populates="availabilities")

    def __repr__(self) -> str:  # pragma: no cover - debugging helper
        return f"<Availability {self.date} {self.slot} {self.state}>"
