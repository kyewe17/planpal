"""Availability domain logic.

Everything here is free of request/session state so the rules can be unit
tested directly and reused by the web layer.

State model
-----------
``yes``   - definitely free
``maybe`` - could probably make it work
``no``    - not free (stored as "no row" in the database)

Clicking a slot cycles ``unset -> yes -> maybe -> unset``.
"""

from __future__ import annotations

import calendar
from datetime import date, datetime

from sqlalchemy import select

from extensions import db
from models import (
    ACTIVE_STATES,
    STATE_MAYBE,
    STATE_NO,
    STATE_YES,
    Availability,
    Event,
    EventParticipant,
    slot_label,
    slot_short,
    utcnow,
)


class AvailabilityError(ValueError):
    """Raised when an availability change is not allowed."""


# --------------------------------------------------------------------------- #
# Parsing and state helpers
# --------------------------------------------------------------------------- #
def parse_iso_date(value: object) -> date:
    """Parse a ``YYYY-MM-DD`` value into a :class:`datetime.date`."""
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, date):
        return value
    text = str(value or "").strip()
    if not text:
        raise ValueError("A date is required (YYYY-MM-DD).")
    try:
        return date.fromisoformat(text)
    except ValueError as exc:
        raise ValueError(f"{value!r} is not a valid date (use YYYY-MM-DD).") from exc


def normalize_state(value: object) -> str | None:
    """Normalise user input into ``yes``/``maybe`` or ``None`` (unavailable)."""
    text = str(value or "").strip().lower()
    if text in ("", "no", "none", "off", "unavailable", "false", "0"):
        return None
    if text in ("yes", "y", "true", "1", "on", "available"):
        return STATE_YES
    if text in ("maybe", "m", "tentative", "perhaps"):
        return STATE_MAYBE
    raise ValueError(f"Unknown availability state: {value!r}")


def cycle_state(current: str | None) -> str | None:
    """Next state in the click cycle: unset -> yes -> maybe -> unset."""
    if current == STATE_YES:
        return STATE_MAYBE
    if current == STATE_MAYBE:
        return None
    return STATE_YES


# --------------------------------------------------------------------------- #
# Validation + writes
# --------------------------------------------------------------------------- #
def validate_slot(event: Event, slot: str) -> None:
    """Raise :class:`AvailabilityError` when ``slot`` is not on this event."""
    if slot not in event.slot_list:
        raise AvailabilityError(f"{slot_label(slot)} is not a time slot on this event.")


def validate_date(event: Event, day: date) -> None:
    """Raise :class:`AvailabilityError` when ``day`` is outside the date range."""
    if day < event.start_date or day > event.end_date:
        raise AvailabilityError(
            f"{day.isoformat()} is outside this event's dates "
            f"({event.start_date.isoformat()} to {event.end_date.isoformat()})."
        )


def get_state(event_id: int, user_id: int, day: date, slot: str) -> str | None:
    """Return the stored state for one slot, or ``None`` when unset."""
    row = db.session.scalar(
        select(Availability).where(
            Availability.event_id == event_id,
            Availability.user_id == user_id,
            Availability.date == day,
            Availability.slot == slot,
        )
    )
    return row.state if row else None


def upsert_availability(
    event: Event,
    user_id: int,
    day: date,
    slot: str,
    state: object,
) -> str | None:
    """Create, update or delete one availability row.

    ``state="no"`` (or an empty value) deletes the row, because unavailable is
    represented by the absence of a row. Returns the stored state, or ``None``
    for "unavailable". The caller is responsible for committing.
    """
    if not event.is_open:
        raise AvailabilityError("This poll is closed, so availability can't change.")
    if db.session.get(EventParticipant, (event.id, user_id)) is None:
        raise AvailabilityError("Join this event before saving availability.")
    validate_date(event, day)
    validate_slot(event, slot)

    normalized = normalize_state(state)
    existing = db.session.scalar(
        select(Availability).where(
            Availability.event_id == event.id,
            Availability.user_id == user_id,
            Availability.date == day,
            Availability.slot == slot,
        )
    )

    if normalized is None:
        if existing is not None:
            db.session.delete(existing)
        return None

    if existing is not None:
        existing.state = normalized
        existing.updated_at = utcnow()
    else:
        db.session.add(
            Availability(
                event_id=event.id,
                user_id=user_id,
                date=day,
                slot=slot,
                state=normalized,
            )
        )
    return normalized


def save_availability_bulk(
    event: Event,
    user_id: int,
    changes: object,
) -> tuple[list[dict], list[str]]:
    """Apply many slot changes, collecting errors instead of failing fast.

    Returns ``(saved_changes, error_messages)``. Valid changes are applied even
    when other rows in the payload are rejected.
    """
    saved: list[dict] = []
    errors: list[str] = []
    if not isinstance(changes, list):
        return saved, ["Expected a list of availability changes."]

    for raw in changes:
        if not isinstance(raw, dict):
            errors.append("Each change needs a date, slot and state.")
            continue
        try:
            day = parse_iso_date(raw.get("date"))
            slot = str(raw.get("slot") or "").strip().lower()
            state = upsert_availability(event, user_id, day, slot, raw.get("state"))
        except (AvailabilityError, ValueError) as exc:
            errors.append(str(exc))
            continue
        saved.append(
            {"date": day.isoformat(), "slot": slot, "state": state or STATE_NO}
        )
    return saved, errors


# --------------------------------------------------------------------------- #
# Calendar building
# --------------------------------------------------------------------------- #
def month_span(start: date, end: date) -> list[tuple[int, int]]:
    """Return every ``(year, month)`` touched by ``start``..``end``."""
    months: list[tuple[int, int]] = []
    year, month = start.year, start.month
    last = (end.year, end.month)
    while (year, month) <= last:
        months.append((year, month))
        if month == 12:
            year, month = year + 1, 1
        else:
            month += 1
    return months


def build_month_grid(
    year: int,
    month: int,
    start_date: date,
    end_date: date,
    today: date | None = None,
) -> list[list[dict | None]]:
    """Build a Monday-first 7-column grid for one month.

    Leading/trailing padding cells are ``None``; real days are dicts with the
    date, an ``in_range`` flag and an ``is_today`` flag.
    """
    today = today or date.today()
    first_weekday, days_in_month = calendar.monthrange(year, month)

    grid: list[list[dict | None]] = []
    week: list[dict | None] = [None] * first_weekday
    for day_number in range(1, days_in_month + 1):
        day = date(year, month, day_number)
        week.append(
            {
                "date": day,
                "iso": day.isoformat(),
                "day": day_number,
                "in_range": start_date <= day <= end_date,
                "is_today": day == today,
            }
        )
        if len(week) == 7:
            grid.append(week)
            week = []
    if week:
        week.extend([None] * (7 - len(week)))
        grid.append(week)
    return grid


def build_calendar(
    event: Event,
    today: date | None = None,
    cell_builder=None,
) -> list[dict]:
    """Return month panels (with per-day slot payloads) for an event range."""
    months: list[dict] = []
    for year, month in month_span(event.start_date, event.end_date):
        weeks: list[list[dict | None]] = []
        for raw_week in build_month_grid(
            year, month, event.start_date, event.end_date, today
        ):
            week: list[dict | None] = []
            for cell in raw_week:
                if cell is None:
                    week.append(None)
                    continue
                enriched = dict(cell)
                enriched["slots"] = cell_builder(cell["date"]) if cell_builder else []
                week.append(enriched)
            weeks.append(week)
        months.append(
            {
                "key": f"{year:04d}-{month:02d}",
                "label": date(year, month, 1).strftime("%B %Y"),
                "weeks": weeks,
            }
        )
    return months


def my_state_cells(event: Event, state_map: dict[tuple[str, str], str]):
    """Return a cell builder showing the current user's own states."""

    def build(day: date) -> list[dict]:
        return [
            {
                "key": slot,
                "label": slot_label(slot),
                "short": slot_short(slot),
                "state": state_map.get((day.isoformat(), slot)),
            }
            for slot in event.slot_list
        ]

    return build


# --------------------------------------------------------------------------- #
# Heatmap + ranking
# --------------------------------------------------------------------------- #
def build_availability_matrix(
    event: Event,
    rows: list[Availability],
) -> dict[tuple[str, str], dict[str, list]]:
    """Group rows into ``{(iso_date, slot): {"yes": [...], "maybe": [...]}}``.

    Rows outside the current range or with retired slots are ignored, which
    keeps results sane after the host edits the poll.
    """
    matrix: dict[tuple[str, str], dict[str, list]] = {}
    for row in rows:
        if row.date < event.start_date or row.date > event.end_date:
            continue
        if row.slot not in event.slot_list or row.state not in ACTIVE_STATES:
            continue
        bucket = matrix.setdefault(
            (row.date.isoformat(), row.slot),
            {STATE_YES: [], STATE_MAYBE: []},
        )
        bucket[row.state].append(row.user)
    return matrix


def heat_level(yes_count: int, maybe_count: int, total_people: int) -> int:
    """Map attendance to a 0-4 heat level used for Tailwind classes."""
    if total_people <= 0 or (yes_count <= 0 and maybe_count <= 0):
        return 0
    score = (yes_count + 0.5 * maybe_count) / total_people
    if score < 0.25:
        return 1
    if score < 0.5:
        return 2
    if score < 0.75:
        return 3
    return 4


def heat_cell_builder(event: Event, matrix: dict, total_people: int):
    """Return a cell builder for the results heatmap."""

    def build(day: date) -> list[dict]:
        cells: list[dict] = []
        for slot in event.slot_list:
            bucket = matrix.get(
                (day.isoformat(), slot), {STATE_YES: [], STATE_MAYBE: []}
            )
            yes = bucket[STATE_YES]
            maybe = bucket[STATE_MAYBE]
            cells.append(
                {
                    "key": slot,
                    "label": slot_label(slot),
                    "short": slot_short(slot),
                    "yes": [user.display_name for user in yes],
                    "maybe": [user.display_name for user in maybe],
                    "yes_count": len(yes),
                    "maybe_count": len(maybe),
                    "total": total_people,
                    "level": heat_level(len(yes), len(maybe), total_people),
                }
            )
        return cells

    return build


def rank_slots(event: Event, matrix: dict, total_people: int) -> list[dict]:
    """Rank every slot: most yes, then most maybe, then earliest."""
    slot_order = {slot: index for index, slot in enumerate(event.slot_list)}
    ranked: list[dict] = []
    for day in event.date_span:
        for slot in event.slot_list:
            bucket = matrix.get(
                (day.isoformat(), slot), {STATE_YES: [], STATE_MAYBE: []}
            )
            yes = bucket[STATE_YES]
            maybe = bucket[STATE_MAYBE]
            ranked.append(
                {
                    "date": day,
                    "iso": day.isoformat(),
                    "slot": slot,
                    "slot_label": slot_label(slot),
                    "yes": [user.display_name for user in yes],
                    "maybe": [user.display_name for user in maybe],
                    "yes_count": len(yes),
                    "maybe_count": len(maybe),
                    "total": total_people,
                    "level": heat_level(len(yes), len(maybe), total_people),
                }
            )
    ranked.sort(
        key=lambda item: (
            -item["yes_count"],
            -item["maybe_count"],
            item["date"],
            slot_order[item["slot"]],
        )
    )
    return ranked


def best_slots(ranked: list[dict], limit: int = 3) -> list[dict]:
    """Return the top ``limit`` slots that at least one person said yes to."""
    return [item for item in ranked if item["yes_count"] > 0][:limit]


def participant_statuses(
    event: Event,
    participants: list[EventParticipant],
    matrix: dict,
) -> list[dict]:
    """Per-participant response status and yes/maybe counts for the sidebar."""
    tallies: dict[int, dict[str, int]] = {}
    for bucket in matrix.values():
        for state in ACTIVE_STATES:
            for user in bucket.get(state, []):
                tally = tallies.setdefault(user.id, {STATE_YES: 0, STATE_MAYBE: 0})
                tally[state] += 1

    statuses: list[dict] = []
    for participant in participants:
        user = participant.user
        tally = tallies.get(user.id, {STATE_YES: 0, STATE_MAYBE: 0})
        statuses.append(
            {
                "user": user,
                "participant": participant,
                "is_owner": participant.user_id == event.owner_id,
                "responded": participant.has_responded
                or (tally[STATE_YES] + tally[STATE_MAYBE]) > 0,
                "yes_count": tally[STATE_YES],
                "maybe_count": tally[STATE_MAYBE],
                "last_updated": participant.last_responded_at,
            }
        )
    return statuses


def count_states(rows: list[Availability]) -> dict[str, int]:
    """Count a single user's yes/maybe answers (used for the sidebar summary)."""
    return {
        "yes": sum(1 for row in rows if row.state == STATE_YES),
        "maybe": sum(1 for row in rows if row.state == STATE_MAYBE),
    }
