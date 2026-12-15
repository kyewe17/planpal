"""Unit tests for the pure availability logic in ``availability.py``."""

from __future__ import annotations

from datetime import date, timedelta

import pytest
from sqlalchemy import select

from availability import (
    AvailabilityError,
    best_slots,
    build_availability_matrix,
    build_month_grid,
    count_states,
    cycle_state,
    heat_level,
    normalize_state,
    participant_statuses,
    rank_slots,
    save_availability_bulk,
    upsert_availability,
)
from extensions import db
from models import (
    STATE_MAYBE,
    STATE_YES,
    STATUS_CLOSED,
    Availability,
    EventParticipant,
    utcnow,
)


@pytest.fixture()
def event_and_owner(make_user, make_event):
    """A 5-day event with morning/evening slots owned by ``alex``."""
    owner = make_user("alex")
    event = make_event(
        owner=owner,
        start=date(2026, 3, 2),
        days=5,
        slots=("morning", "evening"),
    )
    return event, owner


def add_participant(event, user) -> None:
    """Join ``user`` to ``event`` directly (bypassing the HTTP layer)."""
    db.session.add(EventParticipant(event_id=event.id, user_id=user.id))
    db.session.commit()


# --------------------------------------------------------------------------- #
# State machine + parsing
# --------------------------------------------------------------------------- #
def test_cycle_state_walks_yes_maybe_unset():
    assert cycle_state(None) == STATE_YES
    assert cycle_state(STATE_YES) == STATE_MAYBE
    assert cycle_state(STATE_MAYBE) is None


def test_normalize_state_accepts_aliases_and_rejects_garbage():
    assert normalize_state("YES") == STATE_YES
    assert normalize_state("maybe") == STATE_MAYBE
    assert normalize_state("no") is None
    assert normalize_state("") is None
    assert normalize_state(None) is None
    with pytest.raises(ValueError):
        normalize_state("absolutely")


def test_build_month_grid_pads_to_full_weeks():
    # 1 March 2026 is a Sunday, so the first row needs six leading blanks.
    grid = build_month_grid(2026, 3, date(2026, 3, 2), date(2026, 3, 6))
    assert all(len(week) == 7 for week in grid)
    assert grid[0][:6] == [None] * 6
    assert grid[0][6]["day"] == 1
    assert grid[0][6]["in_range"] is False  # 1 March is before the event starts
    assert grid[1][0]["day"] == 2
    assert grid[1][0]["in_range"] is True


# --------------------------------------------------------------------------- #
# Upsert behaviour
# --------------------------------------------------------------------------- #
def test_upsert_creates_then_updates_a_single_row(event_and_owner):
    event, owner = event_and_owner
    day = event.start_date

    assert upsert_availability(event, owner.id, day, "morning", "yes") == STATE_YES
    db.session.commit()
    assert upsert_availability(event, owner.id, day, "morning", "maybe") == STATE_MAYBE
    db.session.commit()

    rows = db.session.scalars(
        select(Availability).where(
            Availability.event_id == event.id,
            Availability.user_id == owner.id,
            Availability.date == day,
            Availability.slot == "morning",
        )
    ).all()
    assert len(rows) == 1
    assert rows[0].state == STATE_MAYBE


def test_unavailable_deletes_the_row(event_and_owner):
    event, owner = event_and_owner
    day = event.start_date
    upsert_availability(event, owner.id, day, "evening", "yes")
    db.session.commit()

    assert upsert_availability(event, owner.id, day, "evening", "no") is None
    db.session.commit()

    remaining = db.session.scalars(
        select(Availability).where(Availability.user_id == owner.id)
    ).all()
    assert remaining == []


def test_upsert_rejects_dates_outside_the_event_range(event_and_owner):
    event, owner = event_and_owner
    with pytest.raises(AvailabilityError):
        upsert_availability(
            event, owner.id, event.end_date + timedelta(days=1), "morning", "yes"
        )


def test_upsert_rejects_slots_the_event_does_not_use(event_and_owner):
    event, owner = event_and_owner
    with pytest.raises(AvailabilityError):
        upsert_availability(event, owner.id, event.start_date, "afternoon", "yes")


def test_upsert_requires_membership(make_user, event_and_owner):
    event, _owner = event_and_owner
    stranger = make_user("stranger")
    with pytest.raises(AvailabilityError):
        upsert_availability(event, stranger.id, event.start_date, "morning", "yes")


def test_closed_poll_rejects_changes(event_and_owner):
    event, owner = event_and_owner
    event.status = STATUS_CLOSED
    db.session.commit()
    with pytest.raises(AvailabilityError):
        upsert_availability(event, owner.id, event.start_date, "morning", "yes")


def test_bulk_save_keeps_valid_rows_and_reports_errors(event_and_owner):
    event, owner = event_and_owner
    saved, errors = save_availability_bulk(
        event,
        owner.id,
        [
            {"date": event.start_date.isoformat(), "slot": "morning", "state": "yes"},
            {"date": "2030-01-01", "slot": "morning", "state": "yes"},
            {"date": event.start_date.isoformat(), "slot": "afternoon", "state": "yes"},
        ],
    )
    db.session.commit()

    assert len(saved) == 1
    assert saved[0]["state"] == STATE_YES
    assert len(errors) == 2


# --------------------------------------------------------------------------- #
# Heatmap + ranking
# --------------------------------------------------------------------------- #
def test_heat_level_scale():
    assert heat_level(0, 0, 5) == 0
    assert heat_level(1, 0, 5) == 1
    assert heat_level(2, 0, 5) == 2
    assert heat_level(3, 0, 5) == 3
    assert heat_level(5, 0, 5) == 4
    assert heat_level(2, 2, 5) == 3


def test_rank_slots_prefers_yes_then_maybe_then_earliest(
    event_and_owner, make_user
):
    event, owner = event_and_owner
    bob = make_user("bob")
    cara = make_user("cara")
    add_participant(event, bob)
    add_participant(event, cara)

    first = event.start_date
    second = event.start_date + timedelta(days=1)
    upsert_availability(event, owner.id, first, "evening", "yes")
    upsert_availability(event, bob.id, first, "evening", "yes")  # 2 yes, earliest
    upsert_availability(event, owner.id, second, "evening", "yes")
    upsert_availability(event, bob.id, second, "evening", "maybe")  # 1 yes
    upsert_availability(event, cara.id, first, "morning", "maybe")
    db.session.commit()

    rows = db.session.scalars(
        select(Availability).where(Availability.event_id == event.id)
    ).all()
    matrix = build_availability_matrix(event, rows)
    ranked = rank_slots(event, matrix, total_people=3)

    assert ranked[0]["date"] == first
    assert ranked[0]["slot"] == "evening"
    assert ranked[0]["yes_count"] == 2
    assert ranked[0]["level"] == 3  # 2 of 3 people is strong, but not "everyone"
    assert set(ranked[0]["yes"]) == {"Alex", "Bob"}

    # Every slot with a yes outranks every slot without one.
    yes_flags = [item["yes_count"] > 0 for item in ranked]
    assert yes_flags == sorted(yes_flags, reverse=True)

    maybe_only = next(
        item for item in ranked if item["slot"] == "morning" and item["maybe_count"] == 1
    )
    assert maybe_only["yes_count"] == 0
    assert maybe_only["level"] == 1  # half a yes out of three people

    best = best_slots(ranked, limit=3)
    assert len(best) == 2  # only two slots actually have a "yes"
    assert all(item["yes_count"] > 0 for item in best)
    assert [item["yes_count"] for item in best] == [2, 1]


def test_availability_matrix_ignores_retired_rows(event_and_owner):
    event, owner = event_and_owner
    db.session.add(
        Availability(
            event_id=event.id,
            user_id=owner.id,
            date=event.end_date + timedelta(days=3),
            slot="morning",
            state=STATE_YES,
        )
    )
    db.session.add(
        Availability(
            event_id=event.id,
            user_id=owner.id,
            date=event.start_date,
            slot="midnight",
            state=STATE_YES,
        )
    )
    db.session.commit()

    rows = db.session.scalars(
        select(Availability).where(Availability.event_id == event.id)
    ).all()
    assert build_availability_matrix(event, rows) == {}


def test_participant_statuses_and_counts(event_and_owner, make_user):
    event, owner = event_and_owner
    bob = make_user("bob")
    add_participant(event, bob)

    upsert_availability(event, owner.id, event.start_date, "morning", "yes")
    upsert_availability(event, owner.id, event.start_date, "evening", "maybe")
    db.session.commit()

    rows = db.session.scalars(
        select(Availability).where(Availability.event_id == event.id)
    ).all()
    matrix = build_availability_matrix(event, rows)
    statuses = participant_statuses(event, event.participants, matrix)

    assert count_states([row for row in rows if row.user_id == owner.id]) == {
        "yes": 1,
        "maybe": 1,
    }
    assert len(statuses) == 2
    alex_status = next(item for item in statuses if item["user"].id == owner.id)
    bob_status = next(item for item in statuses if item["user"].id == bob.id)
    assert alex_status["is_owner"] is True
    assert alex_status["yes_count"] == 1
    assert bob_status["responded"] is False

    # A saved answer marks the participant as responded.
    participant = db.session.get(EventParticipant, (event.id, owner.id))
    participant.last_responded_at = utcnow()
    db.session.commit()
    statuses = participant_statuses(
        event, event.participants, build_availability_matrix(event, rows)
    )
    assert next(item for item in statuses if item["user"].id == owner.id)[
        "responded"
    ] is True
