# PlanPal

A tiny, private group event planner for 3-10 friends. Create an event, share one
link, and everyone paints the days they are free. PlanPal turns the answers into
a heatmap so the group can pick the slot that actually works.

No public signup, no OAuth, no external services: Flask + SQLite on your machine,
with a dark UI built for phones.

## What it does

- **Invite-only accounts** - registering requires the shared `INVITE_CODE` from
  `.env`; there is no public user directory.
- **Events with a window and time slots** - pick a date range (default: the next
  two weeks) and either whole-day toggles or morning / afternoon / evening.
- **Share link + short code** - `/join/<code>` signs a friend in and drops them
  onto the poll; the 8-character code can be typed by hand too.
- **Three-state availability** - click a slot to cycle `yes -> maybe -> unavailable`.
  Changes autosave in batches; without JavaScript each click is a normal form post.
- **Heatmap results** - per-slot counts, colour intensity, the top three options,
  and who is available when. Participants each show `responded` / `waiting`.
- **Host controls** - edit details, dates and slots, or close and reopen the poll.
  A closed poll is read-only but keeps every answer.
- **Persistence** - SQLite file in `instance/planpal.db`; events survive restarts.

## Stack

| Layer | Choice |
| --- | --- |
| Backend | **Flask 3.1** (server-rendered, blueprint routes) |
| Templates | Jinja2 |
| Styling | **Tailwind CSS 3.4**, compiled to `static/css/app.css` and committed |
| Interactivity | ~320 lines of vanilla JS (`static/js/calendar.js`), progressive enhancement |
| Database | SQLite via **SQLAlchemy 2.1** + Flask-SQLAlchemy |
| Auth | Username + password (`pbkdf2:sha256`), signed cookie sessions, invite code |
| Safety | CSRF token on every POST, parameterised queries, escaped templates |

> **Why Flask instead of FastAPI?** The plan allowed "Flask if simpler". The UI is
> server-rendered Jinja with form posts, so Flask is a shorter path than
> FastAPI + Starlette templates, it matches the rest of this workspace, and its
> stack was already present for Python 3.15. Nothing in the app depends on an
> async API, so FastAPI would add a pydantic layer without buying anything here.

## Quick start (one command after install)

```powershell
cd planpal
python -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install -r requirements.txt
Copy-Item .env.example .env -Force  # then edit SECRET_KEY / INVITE_CODE
python seed.py                   # optional: demo friends + a demo event
python app.py                    # http://127.0.0.1:5000
```

On macOS/Linux the only differences are `source .venv/bin/activate` and
`cp .env.example .env`.

A ready-to-run `.env` with a generated `SECRET_KEY` and
`INVITE_CODE=planpal-friends` is already present in this checkout (it is
git-ignored). Change both before sharing the app with anyone.

### Demo accounts (after `python seed.py`)

| Username | Password | Role |
| --- | --- | --- |
| `alex` | `planpal123` | host of "Friday Night Ramen" |
| `sam` | `planpal123` | participant |
| `jordan` | `planpal123` | participant |

`seed.py` prints the demo event id and its share link. It is idempotent, so
running it twice changes nothing.

### Other ways to run

```powershell
python -m flask --app app run --debug   # Flask CLI auto-discovers create_app()
python -m flask --app app seed-demo     # the same seed data as a CLI command
python -m pytest                        # 36 tests
```

(`flask ...` works too when your Python `Scripts` folder is on `PATH`; the
`python -m flask` form always works.)

By default the dev server binds `127.0.0.1`, so only your machine can reach it.
To let friends on the same Wi-Fi open the share link, set `HOST=0.0.0.0` in
`.env` and use your machine's LAN address (`ipconfig` on Windows) instead of
`127.0.0.1`.

On a Linux host you can serve it with a WSGI server:

```bash
pip install gunicorn
gunicorn 'app:create_app()' --bind 0.0.0.0:8000
```

Use HTTPS (and a real `SECRET_KEY`) if the app is reachable from outside your
home network.

## How a group plans an evening

1. **Alex** signs up with the invite code and creates "Friday Night Ramen" for
   the next two weeks with morning/afternoon/evening slots.
2. Alex copies the share link (`/join/22uj2jfh`) into the group chat.
3. **Sam** opens it, signs in or registers with the invite code, and lands
   directly on the poll - no extra join step.
4. Everyone clicks the slots they could make. Click once for **yes**, again for
   **maybe**, again to clear. The pill in the calendar card reports
   `Saving... -> All changes saved`.
5. Anyone can open **Results** for the heatmap, the top three slots and the
   list of who has answered.
6. Alex closes the poll. Answers freeze, results stay readable, and the winner
   gets booked.

## Data model

```
users              id, username (unique), display_name, password_hash, created_at
events             id, title, description, location, start_date, end_date,
                   time_slots (JSON), join_code (unique), owner_id, status,
                   created_at, closed_at
event_participants event_id + user_id (composite PK), joined_at, last_responded_at
availabilities     id, event_id, user_id, date, slot, state, updated_at
                   UNIQUE(event_id, user_id, date, slot)
```

`state` is `yes` or `maybe`. **"Unavailable" is the absence of a row** - the API
accepts `"no"` and deletes the row, which keeps heatmap counting simple and the
table small. Availability rows outside the current date range or for removed
slots are ignored when results are built, so hosts can safely narrow a poll.

## Routes

| Method | Path | Purpose |
| --- | --- | --- |
| GET | `/` | Landing page for guests, your event dashboard when signed in |
| GET/POST | `/register` | Account creation, gated by `INVITE_CODE` |
| GET/POST | `/login`, POST `/logout` | Session sign-in / sign-out |
| GET | `/events/new` | Create-event form |
| POST | `/events` | Create the event and join as host |
| GET | `/events/<id>` | Event detail + your calendar + participants + share card |
| GET | `/join/<code>` | Shareable invite link; auto-joins after sign-in |
| GET/POST | `/join` | Type an invite code or paste a link |
| POST | `/events/<id>/join` | Join by code from the event page |
| POST | `/events/<id>/availability` | JSON batch autosave, or `toggle=<date>\|<slot>` form fallback |
| GET | `/events/<id>/results` | Heatmap, best slots, response status |
| GET/POST | `/events/<id>/edit` | Host-only edit of details, dates, slots |
| POST | `/events/<id>/status` | Host-only close / reopen the poll |
| POST | `/events/<id>/leave` | Leave an event and delete your answers |

Mutating routes require a valid CSRF token (hidden form field or
`X-CSRF-Token` header). The JSON endpoint returns `403` for non-members, `409`
when the poll is closed, and `400` with a readable message for bad input.

## Project structure

```
planpal/
├── app.py                  # create_app() factory, g.user loader, CSRF guard,
│                           # template filters, error pages, `python app.py`
├── config.py               # .env config with sensible defaults
├── extensions.py           # SQLAlchemy extension + declarative base
├── models.py               # User, Event, EventParticipant, Availability, constants
├── availability.py         # pure domain logic: states, upsert, calendar grid,
│                           # heatmap matrix, ranking, participant status
├── auth.py                 # invite-gated register/login/logout + login_required
├── events.py               # events, joining, availability, results, host controls
├── seed.py                 # demo users + demo event (idempotent)
├── templates/
│   ├── base.html           # dark shell, nav, toasts, footer
│   ├── index.html          # guest hero + event cards
│   ├── login.html / register.html / join.html / error.html
│   ├── event_detail.html   # calendar, share card, participants, host controls
│   ├── event_form.html     # create + edit form (range presets, slot presets)
│   ├── results.html        # best options, heatmap, who's in
│   └── partials/
│       ├── calendar.html   # editable month grid
│       ├── heatmap.html    # results month grid
│       ├── month_pager.html
│       └── participants.html
├── static/
│   ├── css/app.css         # compiled Tailwind (committed, works offline)
│   ├── js/calendar.js      # toggling, autosave, pager, copy, toasts
│   └── favicon.svg
├── assets/tailwind.input.css  # Tailwind source (@layer components)
├── tailwind.config.js / package.json
├── tests/                  # conftest + availability + route tests
├── requirements.txt / .env.example / .gitignore / pytest.ini
└── README.md
```

## Configuration

| Variable | Default | Notes |
| --- | --- | --- |
| `SECRET_KEY` | dev fallback | Signs the session cookie; generate with `python -c "import secrets; print(secrets.token_urlsafe(48))"` |
| `INVITE_CODE` | `planpal-friends` | The only way to create an account |
| `DATABASE_URL` | `sqlite:///instance/planpal.db` | Any SQLAlchemy URL |
| `FLASK_DEBUG` | `1` | `0` disables the reloader |
| `HOST` | `127.0.0.1` | Use `0.0.0.0` to accept LAN connections |
| `PORT` | `5000` | Port for `python app.py` |

Other limits live in `config.py`: 120-day maximum event range, 120-character
titles, 1 MB request cap.

## Tests

```powershell
python -m pytest          # 36 passed
```

- `tests/test_availability.py` - state cycling, validation (date range, slot,
  membership, closed poll), one-row-per-slot upsert, toggle-off deletion, bulk
  saves with partial errors, month-grid padding, heat levels, ranking
  tie-breaks, participant status.
- `tests/test_routes.py` - invite-code gating, login/logout, CSRF rejection,
  event creation + host membership, share-link joining, code enforcement,
  JSON autosave, no-JS toggle fallback, range rejection, closed-poll lockout,
  non-member access, host-only edit/close, leaving.

Tests use an in-memory SQLite database (`StaticPool`) and never touch your demo
data.

## UI notes / rebuilding Tailwind

The compiled `static/css/app.css` is committed, so **Node is not required to run
the app**. If you change templates or `assets/tailwind.input.css`:

```powershell
npm install
npm run build:css      # or: npm run watch:css
```

Dynamic class names built in Python (`heat-0` ... `heat-4`, `state-yes`,
`state-maybe`, `state-none`, toast and badge variants) are safelisted in
`tailwind.config.js`.

Accessibility and UX details: high-contrast slate text on charcoal, indigo/teal
accents, amber for "maybe", state shown with colour **and** border style **and**
icon, `aria-pressed` + descriptive labels on every slot, `aria-live` save status,
keyboard-operable calendar, 44px-ish tap targets on phones, auto-dismissing
toasts, empty states for no events / no answers, and a native `<title>` tooltip
on every heatmap cell when JavaScript is unavailable.

## Known limitations / ideas

- `db.create_all()` instead of migrations - fine for a hobby SQLite file; add
  Alembic if the schema starts changing often.
- No password reset, email verification or per-event custom slot names yet.
- Everything is optimistically updated in the browser; if a save fails three
  times PlanPal says so and keeps the change queued for the next click.
- SQLite is single-file and single-writer; it is perfect for 3-10 friends and not
  meant for a public service.

