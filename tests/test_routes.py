"""Route-level tests: auth gating, creating events, joining, saving, results."""

from __future__ import annotations

from datetime import date, timedelta

from sqlalchemy import select

from extensions import db
from models import Availability, Event, EventParticipant, User

CSRF = "test-csrf-token"
PASSWORD = "planpal123"


def _register_payload(**overrides):
    data = {
        "csrf_token": CSRF,
        "invite_code": "let-me-in",
        "username": "alex",
        "display_name": "Alex Rivera",
        "password": PASSWORD,
        "confirm_password": PASSWORD,
    }
    data.update(overrides)
    return data


# --------------------------------------------------------------------------- #
# Auth
# --------------------------------------------------------------------------- #
def test_landing_page_renders_for_guests(client):
    response = client.get("/")
    assert response.status_code == 200
    assert b"PlanPal" in response.data
    assert b"Create your account" in response.data


def test_register_rejects_a_wrong_invite_code(client, app):
    response = client.post("/register", data=_register_payload(invite_code="nope"))
    assert response.status_code == 400
    assert b"invite code" in response.data.lower()
    assert db.session.scalar(select(User)) is None


def test_register_creates_account_and_signs_in(client, app):
    response = client.post("/register", data=_register_payload())
    assert response.status_code == 302

    user = db.session.scalar(select(User).where(User.username == "alex"))
    assert user is not None
    assert user.check_password(PASSWORD)

    dashboard = client.get("/")
    assert b"Where are we meeting next?" in dashboard.data


def test_login_rejects_bad_password_then_accepts_good_one(client, make_user):
    make_user("alex")
    bad = client.post(
        "/login",
        data={"username": "alex", "password": "wrong", "csrf_token": CSRF},
    )
    assert bad.status_code == 401

    good = client.post(
        "/login",
        data={"username": "alex", "password": PASSWORD, "csrf_token": CSRF},
    )
    assert good.status_code == 302


def test_mutating_posts_without_a_csrf_token_are_rejected(client):
    response = client.post("/login", data={"username": "alex", "password": "x"})
    assert response.status_code == 400
    assert b"session token" in response.data.lower()


def test_logout_returns_to_the_guest_landing(client, login_as):
    login_as("alex")
    response = client.post("/logout", data={"csrf_token": CSRF})
    assert response.status_code == 302
    assert b"Create your account" in client.get("/").data


# --------------------------------------------------------------------------- #
# Creating events
# --------------------------------------------------------------------------- #
def test_new_event_form_requires_login(client):
    response = client.get("/events/new")
    assert response.status_code == 302
    assert "/login" in response.headers["Location"]


def test_create_event_makes_the_host_a_participant(client, login_as, app):
    login_as("alex")
    today = date.today()
    response = client.post(
        "/events",
        data={
            "csrf_token": CSRF,
            "title": "Rooftop dinner",
            "description": "Bring a jacket",
            "location": "Sky bar",
            "start_date": today.isoformat(),
            "end_date": (today + timedelta(days=6)).isoformat(),
            "slot_preset": "parts",
        },
    )
    assert response.status_code == 302

    event = db.session.scalar(select(Event).where(Event.title == "Rooftop dinner"))
    assert event is not None
    assert event.slot_list == ["morning", "afternoon", "evening"]
    assert event.is_open is True
    assert db.session.get(EventParticipant, (event.id, event.owner_id)) is not None


def test_create_event_validates_the_date_range(client, login_as, app):
    login_as("alex")
    today = date.today()
    response = client.post(
        "/events",
        data={
            "csrf_token": CSRF,
            "title": "Backwards",
            "description": "",
            "location": "",
            "start_date": (today + timedelta(days=5)).isoformat(),
            "end_date": today.isoformat(),
            "slot_preset": "allday",
        },
    )
    assert response.status_code == 400
    assert db.session.scalar(select(Event)) is None


# --------------------------------------------------------------------------- #
# Joining
# --------------------------------------------------------------------------- #
def test_share_link_adds_a_logged_in_friend(client, login_as, make_user, make_event, app):
    owner = make_user("alex")
    event = make_event(owner=owner)

    login_as("sam")
    response = client.get(f"/join/{event.join_code}", follow_redirects=False)
    assert response.status_code == 302
    assert response.headers["Location"].endswith(f"/events/{event.id}")

    db.session.expire_all()
    sam = db.session.scalar(select(User).where(User.username == "sam"))
    assert db.session.get(EventParticipant, (event.id, sam.id)) is not None


def test_shared_link_sends_guests_through_login(client, make_user, make_event, app):
    owner = make_user("alex")
    event = make_event(owner=owner)

    response = client.get(f"/join/{event.join_code}", follow_redirects=False)
    assert response.status_code == 302
    assert "/login" in response.headers["Location"]
    assert f"/join/{event.join_code}" in response.headers["Location"]


def test_join_requires_the_matching_code(client, login_as, make_user, make_event, app):
    owner = make_user("alex")
    event = make_event(owner=owner)
    login_as("sam")
    sam = db.session.scalar(select(User).where(User.username == "sam"))

    wrong = client.post(
        f"/events/{event.id}/join",
        data={"csrf_token": CSRF, "code": "definitely-wrong"},
    )
    assert wrong.status_code == 302
    assert db.session.get(EventParticipant, (event.id, sam.id)) is None

    good = client.post(
        f"/events/{event.id}/join",
        data={"csrf_token": CSRF, "code": event.join_code},
    )
    assert good.status_code == 302
    assert db.session.get(EventParticipant, (event.id, sam.id)) is not None


# --------------------------------------------------------------------------- #
# Availability + results
# --------------------------------------------------------------------------- #
def test_json_availability_save_and_heatmap(
    client, login_as, make_user, make_event, app
):
    owner = make_user("alex")
    sam = make_user("sam")
    event = make_event(owner=owner, participants=(sam,), days=3)

    login_as("sam")
    day = event.start_date.isoformat()
    response = client.post(
        f"/events/{event.id}/availability",
        json={"changes": [{"date": day, "slot": "allday", "state": "yes"}]},
        headers={"X-CSRF-Token": CSRF},
    )
    assert response.status_code == 200
    payload = response.get_json()
    assert payload["ok"] is True
    assert payload["saved"][0]["state"] == "yes"
    assert payload["summary"] == {"yes": 1, "maybe": 0}

    row = db.session.scalar(
        select(Availability).where(
            Availability.event_id == event.id,
            Availability.user_id == sam.id,
        )
    )
    assert row is not None and row.state == "yes"

    results = client.get(f"/events/{event.id}/results")
    assert results.status_code == 200
    assert b"Availability heatmap" in results.data
    assert b"Best match" in results.data
    assert b"Sam" in results.data


def test_no_js_toggle_cycles_through_the_states(
    client, login_as, make_user, make_event, app
):
    owner = make_user("alex")
    event = make_event(owner=owner, days=2)
    login_as("alex")

    toggle = f"{event.start_date.isoformat()}|allday"
    first = client.post(
        f"/events/{event.id}/availability",
        data={"csrf_token": CSRF, "toggle": toggle},
    )
    assert first.status_code == 302
    assert first.headers["Location"].endswith("#calendar")

    db.session.expire_all()
    row = db.session.scalar(
        select(Availability).where(Availability.event_id == event.id)
    )
    assert row is not None and row.state == "yes"

    client.post(
        f"/events/{event.id}/availability",
        data={"csrf_token": CSRF, "toggle": toggle},
    )
    db.session.expire_all()
    row = db.session.scalar(
        select(Availability).where(Availability.event_id == event.id)
    )
    assert row.state == "maybe"

    client.post(
        f"/events/{event.id}/availability",
        data={"csrf_token": CSRF, "toggle": toggle},
    )
    db.session.expire_all()
    assert db.session.scalar(select(Availability)) is None


def test_availability_outside_the_range_is_rejected(
    client, login_as, make_user, make_event, app
):
    owner = make_user("alex")
    event = make_event(owner=owner, days=2)
    login_as("alex")

    response = client.post(
        f"/events/{event.id}/availability",
        json={
            "changes": [
                {
                    "date": (event.end_date + timedelta(days=1)).isoformat(),
                    "slot": "allday",
                    "state": "yes",
                }
            ]
        },
        headers={"X-CSRF-Token": CSRF},
    )
    assert response.status_code == 400
    assert "outside" in response.get_json()["error"].lower()


def test_closed_polls_reject_availability_changes(
    client, login_as, make_user, make_event, app
):
    owner = make_user("alex")
    event = make_event(owner=owner, days=2)
    event.status = "closed"
    db.session.commit()

    login_as("alex")
    response = client.post(
        f"/events/{event.id}/availability",
        json={
            "changes": [
                {"date": event.start_date.isoformat(), "slot": "allday", "state": "yes"}
            ]
        },
        headers={"X-CSRF-Token": CSRF},
    )
    assert response.status_code == 409
    assert db.session.scalar(select(Availability)) is None


def test_non_participants_cannot_read_results(
    client, login_as, make_user, make_event, app
):
    owner = make_user("alex")
    event = make_event(owner=owner)
    login_as("sam")

    results = client.get(f"/events/{event.id}/results")
    assert results.status_code == 302
    assert results.headers["Location"].endswith(f"/events/{event.id}")

    detail = client.get(f"/events/{event.id}")
    assert detail.status_code == 200
    assert b"Join this event" in detail.data


def test_non_participants_cannot_write_availability(
    client, login_as, make_user, make_event, app
):
    owner = make_user("alex")
    event = make_event(owner=owner)
    login_as("sam")

    response = client.post(
        f"/events/{event.id}/availability",
        json={
            "changes": [
                {"date": event.start_date.isoformat(), "slot": "allday", "state": "yes"}
            ]
        },
        headers={"X-CSRF-Token": CSRF},
    )
    assert response.status_code == 403


# --------------------------------------------------------------------------- #
# Host controls
# --------------------------------------------------------------------------- #
def test_only_the_host_can_edit_or_close(client, login_as, make_user, make_event, app):
    owner = make_user("alex")
    event = make_event(owner=owner, participants=(make_user("sam"),))
    login_as("sam")

    assert client.get(f"/events/{event.id}/edit").status_code == 403
    close = client.post(
        f"/events/{event.id}/status",
        data={"csrf_token": CSRF, "action": "close"},
    )
    assert close.status_code == 403

    db.session.expire_all()
    assert db.session.get(Event, event.id).status == "open"


def test_host_can_close_and_reopen_the_poll(client, login_as, make_user, make_event, app):
    owner = make_user("alex")
    event = make_event(owner=owner)
    login_as("alex")

    close = client.post(
        f"/events/{event.id}/status",
        data={"csrf_token": CSRF, "action": "close"},
    )
    assert close.status_code == 302
    db.session.expire_all()
    assert db.session.get(Event, event.id).status == "closed"

    # Results stay readable while closed.
    assert client.get(f"/events/{event.id}/results").status_code == 200

    reopen = client.post(
        f"/events/{event.id}/status",
        data={"csrf_token": CSRF, "action": "reopen"},
    )
    assert reopen.status_code == 302
    db.session.expire_all()
    assert db.session.get(Event, event.id).status == "open"


def test_host_can_edit_event_details(client, login_as, make_user, make_event, app):
    owner = make_user("alex")
    event = make_event(owner=owner, days=3)
    login_as("alex")

    new_start = date.today() + timedelta(days=10)
    response = client.post(
        f"/events/{event.id}/edit",
        data={
            "csrf_token": CSRF,
            "title": "Ramen, but later",
            "description": "Now with gyoza",
            "location": "Tonkotsu Lane",
            "start_date": new_start.isoformat(),
            "end_date": (new_start + timedelta(days=4)).isoformat(),
            "slot_preset": "parts",
        },
    )
    assert response.status_code == 302

    db.session.expire_all()
    updated = db.session.get(Event, event.id)
    assert updated.title == "Ramen, but later"
    assert updated.start_date == new_start
    assert updated.slot_list == ["morning", "afternoon", "evening"]


def test_participants_can_leave_and_hosts_cannot(client, login_as, make_user, make_event, app):
    owner = make_user("alex")
    sam = make_user("sam")
    event = make_event(owner=owner, participants=(sam,))
    login_as("sam")

    left = client.post(f"/events/{event.id}/leave", data={"csrf_token": CSRF})
    assert left.status_code == 302
    assert db.session.get(EventParticipant, (event.id, sam.id)) is None

    # The host is told to close the poll instead of leaving.
    login_as("alex")
    host_left = client.post(
        f"/events/{event.id}/leave", data={"csrf_token": CSRF}, follow_redirects=False
    )
    assert host_left.status_code == 302
    assert db.session.get(EventParticipant, (event.id, owner.id)) is not None


# --------------------------------------------------------------------------- #
# Ops endpoints + reverse-proxy handling (Railway)
# --------------------------------------------------------------------------- #
def test_health_endpoint_is_public_and_returns_ok(client):
    response = client.get("/health")
    assert response.status_code == 200
    assert response.get_json() == {"status": "ok", "app": "planpal"}


def test_share_link_honours_the_forwarded_https_scheme(
    client, login_as, make_user, make_event
):
    owner = make_user("alex")
    event = make_event(owner=owner)
    login_as("alex")

    response = client.get(
        f"/events/{event.id}",
        headers={
            "X-Forwarded-Proto": "https",
            "X-Forwarded-Host": "planpal.example.com",
        },
    )
    assert response.status_code == 200
    html = response.get_data(as_text=True)
    assert f"https://planpal.example.com/join/{event.join_code}" in html


# --------------------------------------------------------------------------- #
# Deleting an event
# --------------------------------------------------------------------------- #
def test_host_can_delete_an_event(client, login_as, make_user, make_event, app):
    owner = make_user("alex")
    sam = make_user("sam")
    event = make_event(owner=owner, participants=(sam,))
    db.session.add(
        Availability(
            event_id=event.id,
            user_id=sam.id,
            date=event.start_date,
            slot="allday",
            state="yes",
        )
    )
    db.session.commit()
    event_id = event.id
    login_as("alex")

    response = client.post(f"/events/{event_id}/delete", data={"csrf_token": CSRF})
    assert response.status_code == 302
    assert response.headers["Location"] == "/"

    # The event, its memberships and its answers all go with it.
    assert db.session.get(Event, event_id) is None
    assert (
        db.session.scalar(
            select(EventParticipant).where(EventParticipant.event_id == event_id)
        )
        is None
    )
    assert (
        db.session.scalar(select(Availability).where(Availability.event_id == event_id))
        is None
    )


def test_only_the_host_can_delete_an_event(client, login_as, make_user, make_event, app):
    owner = make_user("alex")
    sam = make_user("sam")
    event = make_event(owner=owner, participants=(sam,))
    login_as("sam")

    response = client.post(f"/events/{event.id}/delete", data={"csrf_token": CSRF})
    assert response.status_code == 403

    db.session.expire_all()
    assert db.session.get(Event, event.id) is not None
