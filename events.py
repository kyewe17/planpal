"""Event routes: create, share, join, paint availability, view results."""

from __future__ import annotations

import secrets
from datetime import date, timedelta

from flask import (
    Blueprint,
    abort,
    current_app,
    flash,
    g,
    jsonify,
    redirect,
    render_template,
    request,
    url_for,
)
from sqlalchemy import delete, select
from sqlalchemy.orm import selectinload

from auth import login_required
from availability import (
    AvailabilityError,
    best_slots,
    build_availability_matrix,
    build_calendar,
    count_states,
    cycle_state,
    get_state,
    heat_cell_builder,
    my_state_cells,
    parse_iso_date,
    participant_statuses,
    rank_slots,
    save_availability_bulk,
    upsert_availability,
)
from extensions import db
from models import (
    SLOT_ALL_DAY,
    STATUS_CLOSED,
    STATUS_OPEN,
    TIME_SLOT_PRESETS,
    Availability,
    Event,
    EventParticipant,
    slot_label,
    utcnow,
)

events_bp = Blueprint("events", __name__)

#: Characters that survive being read aloud in a group chat.
CODE_ALPHABET = "abcdefghjkmnpqrstuvwxyz23456789"
JOIN_CODE_LENGTH = 8


# --------------------------------------------------------------------------- #
# Small helpers
# --------------------------------------------------------------------------- #
def _new_join_code(length: int = JOIN_CODE_LENGTH) -> str:
    """Generate a unique, chat-friendly join code."""
    while True:
        code = "".join(secrets.choice(CODE_ALPHABET) for _ in range(length))
        exists = db.session.scalar(select(Event.id).where(Event.join_code == code))
        if exists is None:
            return code


def _participant(event_id: int, user_id: int) -> EventParticipant | None:
    """Return the membership row for this user/event, if any."""
    return db.session.get(EventParticipant, (event_id, user_id))


def _event_cards(events: list[Event]) -> list[dict]:
    """Attach the numbers the dashboard cards need."""
    cards = []
    for event in events:
        participant_count = len(event.participants)
        responded = sum(1 for row in event.participants if row.has_responded)
        cards.append(
            {
                "event": event,
                "participant_count": participant_count,
                "responded": responded,
                "is_owner": event.owner_id == g.user.id,
            }
        )
    return cards


def _parse_range(form) -> tuple[date | None, date | None, list[str]]:
    """Parse the start/end date inputs and validate the range."""
    errors: list[str] = []
    max_days = current_app.config["MAX_EVENT_RANGE_DAYS"]

    try:
        start = parse_iso_date(form.get("start_date"))
    except ValueError:
        start = None
        errors.append("Choose a valid start date.")
    try:
        end = parse_iso_date(form.get("end_date"))
    except ValueError:
        end = None
        errors.append("Choose a valid end date.")

    if start is not None and end is not None:
        if end < start:
            errors.append("The end date must be on or after the start date.")
        elif (end - start).days + 1 > max_days:
            errors.append(f"Keep the date range to {max_days} days or fewer.")
    return start, end, errors


def _parse_slots(form) -> list[str]:
    """Map the ``slot_preset`` radio to the stored slot-key list."""
    preset = (form.get("slot_preset") or "allday").strip().lower()
    return list(TIME_SLOT_PRESETS.get(preset, TIME_SLOT_PRESETS["allday"]))


def _code_from_input(raw: str) -> str:
    """Accept either a bare code or a pasted invite link."""
    text = (raw or "").strip().rstrip("/")
    if "/" in text:
        text = text.rsplit("/", 1)[-1]
    return text.lower()


def _event_form_values(form) -> dict:
    """Keep whatever the user typed so a failed submit isn't lost."""
    return {
        "title": form.get("title", ""),
        "description": form.get("description", ""),
        "location": form.get("location", ""),
        "start_date": form.get("start_date", ""),
        "end_date": form.get("end_date", ""),
        "slot_preset": form.get("slot_preset", "allday"),
    }


def _default_form_values() -> dict:
    """Sensible defaults: today through the next two weeks."""
    today = date.today()
    return {
        "title": "",
        "description": "",
        "location": "",
        "start_date": today.isoformat(),
        "end_date": (today + timedelta(days=13)).isoformat(),
        "slot_preset": "allday",
    }


def _clean_event_form(form) -> tuple[dict, list[str]]:
    """Validate the shared create/edit fields and return cleaned values."""
    errors: list[str] = []
    title = (form.get("title") or "").strip()
    description = (form.get("description") or "").strip()
    location = (form.get("location") or "").strip()

    if not title:
        errors.append("Give the event a title.")
    elif len(title) > current_app.config["MAX_TITLE_LENGTH"]:
        errors.append(
            f"Titles must be {current_app.config['MAX_TITLE_LENGTH']} characters or fewer."
        )
    if len(description) > current_app.config["MAX_DESCRIPTION_LENGTH"]:
        errors.append(
            f"Descriptions must be {current_app.config['MAX_DESCRIPTION_LENGTH']} characters or fewer."
        )
    if len(location) > current_app.config["MAX_LOCATION_LENGTH"]:
        errors.append(
            f"Locations must be {current_app.config['MAX_LOCATION_LENGTH']} characters or fewer."
        )

    start, end, range_errors = _parse_range(form)
    errors.extend(range_errors)

    return (
        {
            "title": title,
            "description": description,
            "location": location or None,
            "start_date": start,
            "end_date": end,
            "time_slots": _parse_slots(form),
        },
        errors,
    )


# --------------------------------------------------------------------------- #
# Landing + event creation
# --------------------------------------------------------------------------- #
@events_bp.get("/")
def index():
    """Landing page for guests, dashboard of my events for friends."""
    cards: list[dict] = []
    if g.user is not None:
        events = db.session.scalars(
            select(Event)
            .join(EventParticipant, EventParticipant.event_id == Event.id)
            .where(EventParticipant.user_id == g.user.id)
            .options(selectinload(Event.participants))
            .order_by(Event.status.desc(), Event.start_date.asc(), Event.id.desc())
        ).all()
        cards = _event_cards(list(events))
    return render_template("index.html", cards=cards)


@events_bp.get("/events/new")
@login_required
def new_event():
    """Render the create-event form."""
    return render_template(
        "event_form.html",
        event=None,
        values=_default_form_values(),
        slot_preset="allday",
    )


@events_bp.post("/events")
@login_required
def create():
    """Create an event and make the host its first participant."""
    form = request.form
    values = _event_form_values(form)
    cleaned, errors = _clean_event_form(form)

    if errors:
        for message in errors:
            flash(message, "error")
        return (
            render_template(
                "event_form.html",
                event=None,
                values=values,
                slot_preset=values["slot_preset"],
            ),
            400,
        )

    event = Event(
        title=cleaned["title"],
        description=cleaned["description"],
        location=cleaned["location"],
        start_date=cleaned["start_date"],
        end_date=cleaned["end_date"],
        time_slots=cleaned["time_slots"],
        join_code=_new_join_code(),
        owner_id=g.user.id,
    )
    db.session.add(event)
    db.session.flush()
    db.session.add(EventParticipant(event_id=event.id, user_id=g.user.id))
    db.session.commit()

    flash("Event created - share the link so everyone can pick their days.", "success")
    return redirect(url_for("events.detail", event_id=event.id))


# --------------------------------------------------------------------------- #
# Event detail + joining
# --------------------------------------------------------------------------- #
@events_bp.get("/events/<int:event_id>")
@login_required
def detail(event_id: int):
    """Event detail page with the current user's availability calendar."""
    event = db.get_or_404(Event, event_id)
    participant = _participant(event.id, g.user.id)
    if participant is None:
        # Logged-in visitor without a membership: show the join prompt.
        return render_template("join.html", event=event, code="")

    rows = db.session.scalars(
        select(Availability).where(Availability.event_id == event.id)
    ).all()
    my_rows = [row for row in rows if row.user_id == g.user.id]
    state_map = {
        (row.date.isoformat(), row.slot): row.state for row in my_rows
    }
    matrix = build_availability_matrix(event, rows)

    return render_template(
        "event_detail.html",
        event=event,
        months=build_calendar(
            event, today=date.today(), cell_builder=my_state_cells(event, state_map)
        ),
        statuses=participant_statuses(event, event.participants, matrix),
        summary=count_states(my_rows),
        participant=participant,
        share_url=url_for(
            "events.join_by_link", code=event.join_code, _external=True
        ),
    )


@events_bp.get("/join/<code>")
def join_by_link(code: str):
    """Shareable invite link: sign in first, then join automatically."""
    event = db.session.scalar(
        select(Event).where(Event.join_code == code.strip().lower())
    )
    if event is None:
        abort(404, description="That invite link doesn't match any event.")
    if g.user is None:
        flash("Sign in or create an account to join the event.", "info")
        return redirect(url_for("auth.login", next=request.path))

    if _participant(event.id, g.user.id) is None:
        db.session.add(EventParticipant(event_id=event.id, user_id=g.user.id))
        db.session.commit()
        flash(f"You're in! Mark the days that work for “{event.title}”.", "success")
    return redirect(url_for("events.detail", event_id=event.id))


@events_bp.route("/join", methods=["GET", "POST"])
def join_form():
    """Enter an invite code by hand (e.g. if the link was split by chat)."""
    if request.method != "POST":
        return render_template("join.html", event=None, code="")

    code = (request.form.get("code") or "").strip()
    if not code:
        flash("Enter the invite link or code you were sent.", "error")
        return redirect(url_for("events.join_form"))
    return redirect(url_for("events.join_by_link", code=_code_from_input(code)))


@events_bp.post("/events/<int:event_id>/join")
@login_required
def join_event(event_id: int):
    """Join an event after typing its code on the join prompt."""
    event = db.get_or_404(Event, event_id)
    code = _code_from_input(request.form.get("code") or "")
    if code != event.join_code:
        flash("That code doesn't match this event - check with the host.", "error")
        return redirect(url_for("events.detail", event_id=event.id))

    if _participant(event.id, g.user.id) is None:
        db.session.add(EventParticipant(event_id=event.id, user_id=g.user.id))
        db.session.commit()
        flash(f"You're in! Mark the days that work for “{event.title}”.", "success")
    return redirect(url_for("events.detail", event_id=event.id))



# --------------------------------------------------------------------------- #
# Availability writes (JSON autosave + no-JS form fallback)
# --------------------------------------------------------------------------- #
@events_bp.post("/events/<int:event_id>/availability")
@login_required
def update_availability(event_id: int):
    """Save a participant's availability.

    Accepts either a JSON batch used by ``calendar.js``::

        {"changes": [{"date": "2026-01-14", "slot": "evening", "state": "yes"}]}

    or a single ``toggle=<date>|<slot>`` form field, which cycles the state
    server-side and redirects (works with JavaScript disabled).
    """
    event = db.get_or_404(Event, event_id)
    participant = _participant(event.id, g.user.id)
    wants_json = request.is_json

    if participant is None:
        if wants_json:
            return (
                jsonify(
                    {"ok": False, "error": "Join the event before saving availability."}
                ),
                403,
            )
        abort(403)

    if not event.is_open:
        message = "This poll is closed, so availability can no longer change."
        if wants_json:
            return jsonify({"ok": False, "error": message}), 409
        flash(message, "error")
        return redirect(url_for("events.detail", event_id=event.id))

    if wants_json:
        payload = request.get_json(silent=True) or {}
        changes = payload.get("changes")
        if not isinstance(changes, list) or not changes:
            return (
                jsonify({"ok": False, "error": "Send a non-empty list of changes."}),
                400,
            )

        saved, errors = save_availability_bulk(event, g.user.id, changes)
        if errors and not saved:
            db.session.rollback()
            return jsonify({"ok": False, "error": errors[0], "errors": errors}), 400

        if saved:
            participant.last_responded_at = utcnow()
        db.session.commit()

        my_rows = db.session.scalars(
            select(Availability).where(
                Availability.event_id == event.id,
                Availability.user_id == g.user.id,
            )
        ).all()
        return jsonify(
            {
                "ok": True,
                "saved": saved,
                "errors": errors,
                "summary": count_states(my_rows),
                "responded": True,
            }
        )

    raw_toggle = (request.form.get("toggle") or "").strip()
    if "|" not in raw_toggle:
        flash("Nothing to update.", "error")
        return redirect(url_for("events.detail", event_id=event.id))

    iso_date, slot = raw_toggle.split("|", 1)
    try:
        day = parse_iso_date(iso_date)
        slot = slot.strip().lower()
        next_state = cycle_state(get_state(event.id, g.user.id, day, slot))
        upsert_availability(event, g.user.id, day, slot, next_state or "no")
        participant.last_responded_at = utcnow()
        db.session.commit()
        flash(
            f"{slot_label(slot)} on {day.strftime('%a %d %b')}: "
            f"{next_state or 'unavailable'}.",
            "success",
        )
    except (ValueError, AvailabilityError) as exc:
        db.session.rollback()
        flash(str(exc), "error")
    return redirect(url_for("events.detail", event_id=event.id) + "#calendar")



# --------------------------------------------------------------------------- #
# Results heatmap
# --------------------------------------------------------------------------- #
@events_bp.get("/events/<int:event_id>/results")
@login_required
def results(event_id: int):
    """Heatmap of everyone's availability plus the best slots."""
    event = db.get_or_404(Event, event_id)
    if _participant(event.id, g.user.id) is None:
        flash("Join the event to see everyone's availability.", "info")
        return redirect(url_for("events.detail", event_id=event.id))

    rows = db.session.scalars(
        select(Availability).where(Availability.event_id == event.id)
    ).all()
    matrix = build_availability_matrix(event, rows)
    total_people = len(event.participants)
    ranked = rank_slots(event, matrix, total_people)

    return render_template(
        "results.html",
        event=event,
        months=build_calendar(
            event,
            today=date.today(),
            cell_builder=heat_cell_builder(event, matrix, total_people),
        ),
        best=best_slots(ranked, limit=3),
        statuses=participant_statuses(event, event.participants, matrix),
        total_people=total_people,
        responded_count=sum(1 for row in event.participants if row.has_responded),
        has_responses=any(row["yes_count"] or row["maybe_count"] for row in ranked),
    )



# --------------------------------------------------------------------------- #
# Host controls
# --------------------------------------------------------------------------- #
@events_bp.route("/events/<int:event_id>/edit", methods=["GET", "POST"])
@login_required
def edit(event_id: int):
    """Host-only: edit event details, dates and time slots."""
    event = db.get_or_404(Event, event_id)
    if event.owner_id != g.user.id:
        abort(403, description="Only the host can edit this event.")

    if request.method == "POST":
        values = _event_form_values(request.form)
        cleaned, errors = _clean_event_form(request.form)
        if errors:
            for message in errors:
                flash(message, "error")
            return (
                render_template(
                    "event_form.html",
                    event=event,
                    values=values,
                    slot_preset=values["slot_preset"],
                ),
                400,
            )

        event.title = cleaned["title"]
        event.description = cleaned["description"]
        event.location = cleaned["location"]
        event.start_date = cleaned["start_date"]
        event.end_date = cleaned["end_date"]
        event.time_slots = cleaned["time_slots"]
        db.session.commit()

        flash("Event updated.", "success")
        return redirect(url_for("events.detail", event_id=event.id))

    values = {
        "title": event.title,
        "description": event.description,
        "location": event.location or "",
        "start_date": event.start_date.isoformat(),
        "end_date": event.end_date.isoformat(),
        "slot_preset": "allday" if event.slot_list == [SLOT_ALL_DAY] else "parts",
    }
    return render_template(
        "event_form.html",
        event=event,
        values=values,
        slot_preset=values["slot_preset"],
    )


@events_bp.post("/events/<int:event_id>/status")
@login_required
def update_status(event_id: int):
    """Host-only: close or reopen the poll."""
    event = db.get_or_404(Event, event_id)
    if event.owner_id != g.user.id:
        abort(403, description="Only the host can close or reopen this poll.")

    action = (request.form.get("action") or "").strip().lower()
    if action == "close":
        event.status = STATUS_CLOSED
        event.closed_at = utcnow()
        flash("Poll closed - results are locked in.", "success")
    elif action == "reopen":
        event.status = STATUS_OPEN
        event.closed_at = None
        flash("Poll reopened - everyone can edit again.", "success")
    else:
        flash("Unknown action.", "error")
        return redirect(url_for("events.detail", event_id=event.id))

    db.session.commit()
    return redirect(url_for("events.detail", event_id=event.id))


@events_bp.post("/events/<int:event_id>/leave")
@login_required
def leave(event_id: int):
    """Leave an event (hosts must close it instead)."""
    event = db.get_or_404(Event, event_id)
    if event.owner_id == g.user.id:
        flash("Hosts can't leave their own event - close the poll instead.", "error")
        return redirect(url_for("events.detail", event_id=event.id))

    participant = _participant(event.id, g.user.id)
    if participant is not None:
        db.session.execute(
            delete(Availability).where(
                Availability.event_id == event.id,
                Availability.user_id == g.user.id,
            )
        )
        db.session.delete(participant)
        db.session.commit()
        flash(f"You left “{event.title}”.", "info")
    return redirect(url_for("events.index"))


@events_bp.post("/events/<int:event_id>/delete")
@login_required
def delete_event(event_id: int):
    """Host-only: permanently delete an event, its answers and memberships."""
    event = db.get_or_404(Event, event_id)
    if event.owner_id != g.user.id:
        abort(403)

    title = event.title
    db.session.delete(event)  # cascades to participants + availabilities
    db.session.commit()
    flash(f"“{title}” was deleted.", "info")
    return redirect(url_for("events.index"))

