# Examination Management Portal

> The application code lives in [`exam-portal-upgraded/`](exam-portal-upgraded/); run the commands below from that folder.

A workflow-driven examination operations platform built with Flask and SQLite. It manages the full lifecycle of a college examination — **registration → admin approval → course/examination setup → examiner assignment → slot creation → capacity-constrained student booking (with waitlist) → rubric-based evaluation → results** — with role-based access control, explicit state machines, an append-only audit log, notifications, an auto-scheduling engine, admin analytics, and a JWT-authenticated REST API alongside the web UI.

This is a student project, rebuilt and hardened from an earlier version (see [CHANGES.md](exam-portal-upgraded/CHANGES.md)). The seeded data is synthetic demo data; the portal has no real users and makes no scale claims. What it does claim — and what the test suite verifies — is that the workflow rules are enforced server-side and in the database, and that seat booking stays correct under concurrent requests.

---

## Features

### Workflow

- **Three roles — Admin, Examiner, Student** — with approval-based onboarding: new registrations start as `Pending` and cannot log in until an admin approves them (or rejects them, which is terminal).
- **Catalogue management (Admin):** courses, examinations, per-examination rubrics (criterion, max marks, weightage), and examiner–examination assignments. A configurable department rule (`any` / `same` / `different`, set in Admin → Settings) governs the auto-scheduler: whether it may assign an examiner to an examination from their own department.
- **Slots:** examiners create examination slots (date, start/end time, room, capacity) for examinations they are assigned to. Overlapping slots for the same examiner, and overlapping use of the same room, are rejected at creation time. Back-to-back slots (one ends exactly when the next starts) are allowed.
- **Booking with waitlist:** a student books a slot for an examination. If a seat is free, the booking is `Booked`; if the slot is full, the student joins a waitlist in join order. A student may hold only **one active booking per examination** (`Booked`, `Waitlisted`, or `Evaluated`) — enforced by a partial unique index in the database, not just in Python. Overlapping confirmed bookings for the same student are rejected.
- **Waitlist promotion:** when a booked student cancels, the freed seat is offered — in the same transaction — to the first waitlisted student who has no overlapping confirmed booking. Skipped students keep their waitlist position. The promoted student gets a notification and the promotion is audit-logged.
- **Rubric evaluation:** the evaluation form is generated from the examination's rubrics. Per-criterion scores are stored individually (`evaluation_scores`), and the weighted percentage is computed server-side (see *Design decisions*). Students see a criterion-wise breakdown on their results page, not just a total.
- **Explicit state machines** for users, bookings, and slots (`app/state_machines.py`). Every status change goes through one validation point; illegal transitions (evaluating a cancelled booking, approving an already-rejected user, booking into a closed slot) are rejected server-side. The same states are mirrored by `CHECK` constraints in the schema.
- **Audit log:** every significant state change (approvals, bookings, cancellations, promotions, evaluations, slot closure, schedule acceptance, …) writes an audit row with actor, action, entity, and timestamp, inside the same transaction as the change itself. The table is append-only: SQLite triggers `RAISE(ABORT, …)` on any `UPDATE` or `DELETE`, so history cannot be quietly rewritten even with direct database access. Admins can browse it at **Admin → Audit Log**.
- **Notifications:** an in-app inbox (unread count in the header) plus an `email_outbox` queue. Requests never block on mail: the notification and the queued email are written in the business transaction, and a separate CLI command (`flask --app run send-outbox`) delivers queued mail over SMTP **only if SMTP is configured via environment variables**. Without SMTP config, mail simply stays queued/logged — the portal works fully without an email provider.

### Security

- **Password hashing** with Werkzeug (`generate_password_hash` / `check_password_hash`, scrypt by default). Plaintext passwords are never stored or compared.
- **`SECRET_KEY` from the environment.** If it is unset, the app falls back to an insecure development key and prints a loud warning — convenient for a first run, never acceptable for a deployment.
- **Session cookie hardening:** `HttpOnly` and `SameSite=Lax` always; `Secure` enabled via `SESSION_COOKIE_SECURE=1` behind HTTPS. Sessions last 8 hours.
- **CSRF protection on every web form:** a per-session token is rendered as a hidden field in each form and compared server-side with a constant-time comparison before any POST is processed. The REST API is exempt because it authenticates with a JWT bearer token, not cookies — there is no ambient credential for a cross-site request to abuse.
- **RBAC decorators** on every blueprint route (Admin / Examiner / Student), plus ownership checks in the service layer (a student can only cancel their own booking; an examiner can only evaluate bookings in their own slots).
- **Parameterised SQL everywhere.** All queries use bound parameters; no string-formatted SQL, so there is no SQL-injection surface in the repository layer.

### Auto-scheduling

An admin can generate a proposed timetable instead of creating slots one by one (`app/scheduling/engine.py`, pure Python, no external solver):

- **Inputs:** examinations (sessions needed, duration, capacity), examiners (department, maximum sessions, weekly availability), candidate time windows and rooms, and the department rule.
- **Algorithm:** greedy construction that schedules the most-constrained examinations first, choosing placements by a cost function (examiner load + idle-gap penalty), followed by local-search examiner-reassignment moves that reduce load variance. A deterministic seed makes runs reproducible.
- **Hard constraints are never violated:** examiner overlap, room overlap, examiner availability, per-examiner load cap, and the department rule. **Soft goals** (balanced load, small idle gaps) are optimised, not guaranteed.
- **Honest failure:** sessions that cannot be placed are reported in an *unscheduled* list with reasons, rather than being silently dropped or forced in by breaking a constraint.
- **Preview before commit:** the proposal is stored (`schedule_proposals`) and shown with a constraint report — per-examiner loads, load standard deviation, total idle-gap minutes. Accepting persists all slots in one transaction with a conflict re-check against the live database; discarding throws the proposal away. Nothing is scheduled until an admin accepts.

### REST API

A versioned JSON API at `/api/v1` (JWT bearer auth, HS256, 1-hour default expiry) exposes examinations, slots, booking/cancellation, and a student's bookings and results. It calls the same service layer as the web UI, so booking rules, waitlist behaviour, and audit logging are identical on both surfaces. See the [API reference](#api-reference) below.

### Analytics & statistical moderation (Admin)

- **Slot utilisation %**, **examiner load** (with a `RANK()` window function), **result distribution** (grade bands per course), and **approval turnaround time** in hours — computed with SQL CTEs and aggregates, rendered as inline SVG bar charts (no JavaScript charting library, no CDN).
- **Statistical moderation report:** for each examiner, the mean and standard deviation of their awarded percentages are compared against the cohort using a z-score based on the standard error of the mean. Examiners with `|z| > 2` and at least 5 evaluations are flagged for human review. This is plain descriptive statistics, explicitly labelled as such in the UI — it is not AI/ML, and a flag is a prompt to look, not a verdict (a small, strong class can legitimately produce one).

---

## Architecture

```mermaid
flowchart TD
    Browser["Browser (Jinja pages)"] --> BP["Blueprints<br/>auth · admin · examiner · student"]
    Client["API client (JWT)"] --> API["Blueprint: api<br/>/api/v1"]
    BP --> SVC["Service layer<br/>business rules, state machines,<br/>transactions, audit + notifications"]
    API --> SVC
    SVC --> REPO["Repository layer<br/>parameterised raw SQL"]
    SVC --> ENG["Scheduling engine<br/>pure Python, deterministic"]
    REPO --> DB[("SQLite<br/>WAL · foreign_keys ON<br/>busy_timeout")]
    SVC -. "queued mail" .-> OUT["email_outbox<br/>flask send-outbox (SMTP if configured)"]
```

**Layers, top to bottom:**

1. **Blueprints** (`app/blueprints/`) — HTTP only: parse the request, check the role, call a service, render a template or JSON. Routes contain **no raw SQL**.
2. **Service layer** (`app/services/`) — all business rules: state-machine transitions, conflict checks, booking/waitlist logic, rubric maths, analytics, scheduling orchestration. A service method that changes state does so inside one `BEGIN IMMEDIATE` transaction together with its audit-log and notification writes, so an operation is all-or-nothing.
3. **Repository layer** (`app/repositories/`) — the only place SQL lives. Parameterised raw SQL against SQLite; one short-lived connection per operation (cheap in SQLite, thread-safe without pooling machinery).
4. **Schema** (`app/schema.sql`) — the single source of truth for the database. `CHECK` constraints mirror the state machines, `UNIQUE(student_id, slot_id)` prevents duplicate booking rows, a partial unique index enforces one active booking per student per examination, and triggers make the audit log append-only. Indexes cover the foreign keys and common lookups (slots by exam/date, bookings by slot/student, audit by time/entity).

The frontend is server-rendered Jinja templates plus one CSS file (`app/static/css/style.css`). There is no frontend framework and no CDN dependency, so the app runs fully offline.

### Project structure

```
exam-portal-upgraded/
├── run.py                      # dev entry point (python run.py)
├── requirements.txt            # Flask, Werkzeug, PyJWT, gunicorn, pytest
├── Dockerfile                  # python:3.12-slim, gunicorn on :8000, DB on a volume
├── docker-compose.yml          # one-command run, named volume for the DB
├── pytest.ini
├── app/
│   ├── __init__.py             # application factory, error handlers, CLI commands
│   ├── config.py               # environment-based config (secrets, SMTP, cookies)
│   ├── db.py                   # SQLite connections, WAL, BEGIN IMMEDIATE write txns
│   ├── schema.sql              # single source of truth for the schema
│   ├── security.py             # session auth, RBAC decorators, CSRF
│   ├── state_machines.py       # legal status transitions (user/booking/slot)
│   ├── errors.py               # domain errors -> HTTP status + error code
│   ├── blueprints/             # auth, admin, examiner, student, api (HTTP only)
│   ├── services/               # business logic (auth, booking, evaluation, …)
│   ├── repositories/           # parameterised SQL, one module per aggregate
│   ├── scheduling/engine.py    # greedy + local-search auto-scheduler (pure Python)
│   ├── templates/              # Jinja templates by role + shared base/error
│   └── static/css/style.css    # the one stylesheet
├── scripts/seed_demo.py        # idempotent synthetic demo data
└── tests/                      # pytest suite (see Testing)
```

---

## Quickstart

### Local (Python)

```bash
cd exam-portal-upgraded
python -m venv .venv
# Windows: .venv\Scripts\activate   ·   macOS/Linux: source .venv/bin/activate
pip install -r requirements.txt
flask --app run seed-demo     # create schema + load synthetic demo data (idempotent)
python run.py                 # http://127.0.0.1:5000
```

`seed-demo` is safe to re-run; it skips seeding if data already exists. Demo dates are relative to "today", so upcoming slots are always upcoming and past evaluated slots are always in the past, whenever you seed.

Other CLI commands:

```bash
flask --app run init-db       # create schema only (idempotent)
flask --app run send-outbox   # deliver queued email via SMTP, if configured
```

### Docker

```bash
cd exam-portal-upgraded
docker compose up --build     # http://localhost:8000
```

The container serves with gunicorn (2 workers), keeps the SQLite database on a named volume so data survives restarts, and seeds demo data on first boot. Change `SECRET_KEY` in `docker-compose.yml` before any real deployment — the shipped value is a placeholder.

### Demo accounts

All seeded accounts and data are **synthetic demo data**, created by `scripts/seed_demo.py` for demonstration only.

| Username | Password | Role / notes |
|---|---|---|
| `admin` | `Admin@123` | Admin |
| `prof.mehta`, `prof.rao`, `prof.iyer`, `prof.khan`, `prof.das` | `Examiner@123` | Examiners (various departments) |
| `aarav`, `diya`, `kabir`, `meera`, `rohan`, `sara`, `vikram`, `ananya` | `Student@123` | Students |
| `new.student` | `Student@123` | Student, **Pending** — approve via Admin → Approvals |
| `prof.new` | `Examiner@123` | Examiner, **Pending** — approve via Admin → Approvals |

The seed includes 5 courses / 5 examinations with rubrics, examiner assignments, past slots with completed rubric evaluations (so results, analytics, and the moderation report have something to show), and upcoming slots. One upcoming slot is deliberately full with a waitlist: the EC201 slot (capacity 2) is booked by `rohan` and `ananya`, with `sara` waitlisted at position 1 — cancel either booking and `sara` is promoted automatically, with a notification.

---

## API reference

Base path: `/api/v1`. Authenticate with `POST /auth/login`, then send `Authorization: Bearer <token>` on every other request. Tokens are JWTs signed with HS256 and expire after 1 hour by default (`JWT_EXPIRY_SECONDS`).

Errors always have the shape `{"error": {"code": "<stable string>", "message": "<human text>"}}` with a matching HTTP status (400 validation, 401 unauthenticated/expired token, 403 wrong role, 404 not found, 409 conflict with current state). Paginated lists return `{"data": [...], "page": …, "per_page": …, "total": …}`.

| Method & path | Role | Description |
|---|---|---|
| `POST /api/v1/auth/login` | — | Body `{"username", "password"}` → `{"token", "user"}`. Bad credentials → 401. |
| `GET /api/v1/examinations?page=1&per_page=20` | any authenticated | Paginated list of active examinations (`per_page` capped at 100). |
| `GET /api/v1/examinations/<exam_id>/slots` | any authenticated | Upcoming slots for one examination, with seats remaining. 404 if the examination does not exist. |
| `POST /api/v1/bookings` | Student | Body `{"slot_id": <int>}` → 201 with the booking (`Booked` or `Waitlisted`). Same rules as the web UI. |
| `DELETE /api/v1/bookings/<booking_id>` | Student | Cancel own booking; triggers waitlist promotion if a seat frees up. |
| `GET /api/v1/my/bookings` | Student | The student's bookings with slot/examiner details. |
| `GET /api/v1/my/results` | Student | The student's evaluated results. |

Example:

```bash
TOKEN=$(curl -s -X POST localhost:5000/api/v1/auth/login \
  -H 'Content-Type: application/json' \
  -d '{"username":"aarav","password":"Student@123"}' | python -c "import sys,json;print(json.load(sys.stdin)['token'])")

curl -s localhost:5000/api/v1/examinations -H "Authorization: Bearer $TOKEN"
curl -s -X POST localhost:5000/api/v1/bookings \
  -H "Authorization: Bearer $TOKEN" -H 'Content-Type: application/json' \
  -d '{"slot_id": 4}'
```

---

## Configuration

All configuration is via environment variables (`app/config.py`). Nothing secret is committed to the repo.

| Variable | Default | Purpose |
|---|---|---|
| `SECRET_KEY` | insecure dev fallback + loud warning | Signs session cookies. **Set this in any real deployment.** Generate one with `python -c "from app.config import generate_secret_key; print(generate_secret_key())"`. |
| `JWT_SECRET` | falls back to `SECRET_KEY` | Signs API tokens (HS256). |
| `JWT_EXPIRY_SECONDS` | `3600` | API token lifetime. |
| `DATABASE_PATH` | `instance/examination.db` | SQLite file location (Docker sets `/data/examination.db` on the volume). |
| `SESSION_COOKIE_SECURE` | `0` | Set to `1` behind HTTPS so the session cookie is only sent over TLS. |
| `PORT` | `5000` | Dev server port for `python run.py`. |
| `SMTP_HOST` | unset (mail queued, not sent) | Enables real email delivery via `flask send-outbox`. |
| `SMTP_PORT` | `587` | SMTP port. |
| `SMTP_USERNAME` / `SMTP_PASSWORD` | unset | SMTP credentials, if the server requires auth. |
| `SMTP_FROM` | `portal@example.edu` | Sender address for outgoing mail. |
| `SMTP_USE_TLS` | `1` | STARTTLS for the SMTP connection. |

---

## Testing

```bash
python -m pytest
```

69 tests, all passing, covering:

- **Auth / RBAC / CSRF** — login rules, pending users cannot log in, role boundaries on every blueprint, CSRF token required on POST forms.
- **State machines** — legal transitions pass, illegal ones are rejected.
- **Booking / waitlist / conflicts** — seat allocation, waitlist order, promotion on cancellation (including skipping a waitlisted student with an overlapping booking), one-active-booking-per-exam, examiner/room/student overlap rejection, back-to-back slots allowed.
- **Concurrency** — 20 threads racing for 1 seat produce exactly 1 `Booked` and 19 `Waitlisted` with unique positions; 25 threads racing for 5 seats likewise. No overselling, no lost updates, no "database is locked" failures.
- **Rubric maths** — weighted percentage normalisation, including weights that do not sum to 100 and all-zero weights.
- **Scheduler** — feasible instances fully scheduled with no hard-constraint violations, infeasible instances report unscheduled sessions with reasons, load balancing improves on the greedy result, and output is deterministic for a fixed seed.
- **API** — login/token flow, role enforcement, booking lifecycle, error format and status codes.

Tests run against isolated temporary databases created through the same application factory, so they exercise the real stack (routes → services → repositories → SQLite) rather than mocks of it.

---

## Design decisions

**Why SQLite?** The portal is a single-institution, single-server application with a modest write rate (bookings, evaluations, approvals). SQLite in WAL mode gives real transactions, foreign keys, constraints, triggers, and window functions with zero operational overhead — no database server to install, secure, or back up separately; the whole database is one file on a volume. Its known limit is write concurrency: SQLite serialises writers. For this workload that is a feature as much as a limitation (see below), and the repository layer isolates all SQL so a move to PostgreSQL is a contained change (see *Limitations & future work*).

**Why raw SQL repositories instead of an ORM?** The interesting correctness properties of this system live in SQL: the conditional seat update, the partial unique index, interval-overlap predicates, `RANK()` and CTE-based analytics, append-only triggers. Writing that SQL explicitly keeps it visible, reviewable, and explainable, and the repository layer keeps it out of routes and services. Parameterised queries everywhere keep it safe. An ORM would add a dependency and hide exactly the statements worth showing.

**Why hand-rolled CSRF instead of Flask-WTF?** The mechanism is small and worth understanding rather than importing: generate a random token into the session, render it as a hidden field in every form, and on each POST compare the submitted token against the session token with `hmac.compare_digest` (constant-time, so the comparison does not leak the token byte-by-byte through timing). Doing it by hand keeps the dependency list at Flask + PyJWT and makes the protection auditable in one file (`app/security.py`). The API is exempt because bearer-token auth has no ambient cookie credential to abuse.

**Why `BEGIN IMMEDIATE` + a conditional `UPDATE` for booking?** Two separate problems, two mechanisms:

1. *Overselling the last seat.* The seat is taken with a single conditional statement — decrement `available_seats` **only where `available_seats > 0`**, flipping the slot to `Full` in the same statement — and the code checks how many rows the update touched. The check and the decrement are one atomic operation at write time, so two simultaneous requests cannot both observe "1 seat left" and both take it. This atomic-decrement idea was present in the original project and was deliberately kept.
2. *Multi-statement consistency.* Booking is not just the decrement: it is also the booking row, the audit entry, and possibly a waitlist position or a promotion. Those writes happen inside a `BEGIN IMMEDIATE` transaction, which takes SQLite's write lock up front and serialises writers. That avoids the classic SQLite failure where a deferred transaction reads, then tries to upgrade to a write lock mid-operation and dies with "database is locked" after doing partial work. Combined with `busy_timeout`, concurrent booking attempts queue briefly and then proceed in order; losers of the seat race join the waitlist in join order instead of erroring.

**Rubric weighting maths.** Each criterion contributes `score / max_marks × weight`; the percentage is that sum divided by the total weight, × 100. Normalising by the actual total weight means weights do not need to sum to 100 (weights of 2/3/5 behave exactly like 20/30/50), and if every weight is zero the criteria are treated as equally weighted instead of dividing by zero. The computation is server-side only — the client submits raw criterion scores, never a total.

**Interval overlap.** Two intervals overlap iff `start < other_end AND other_start < end`. The strict inequalities are what make back-to-back slots (10:00–11:00 and 11:00–12:00) legal while any true overlap is rejected — for examiner slots, room use, and student bookings alike.

---

## Honest limitations & future work

What this project is **not**, stated plainly:

- **No real users, no production deployment, no measured scale.** All data is synthetic seed data. The concurrency tests prove correctness under thread races on one machine; they are not a load test and say nothing about thousands of simultaneous users.
- **SQLite serialises writers.** Correct for this workload, but it caps write throughput and ties the app to one server with the database file on local disk. The scale-out path is PostgreSQL: the repository layer is the only place SQL lives, `BEGIN IMMEDIATE` becomes a transaction with `SELECT … FOR UPDATE` on the slot row (or the same conditional `UPDATE`, which works unchanged), and a connection pool replaces per-operation connections. That in turn enables multiple stateless app servers behind a load balancer — sessions are already cookie-based and signed, but a shared session store or sticky sessions would need a decision, and the JWT API tier is stateless already.
- **No caching layer.** Slot listings and analytics hit SQLite directly. At institutional scale, a read cache (or read replicas, post-Postgres) for slot listings would be the first addition; it is unnecessary complexity at current size.
- **Email is best-effort.** Mail is queued in `email_outbox` and sent by a manually/run-periodically CLI command over SMTP if configured. A real deployment would use a transactional email provider with retries, bounce handling, and a scheduled sender instead of a CLI invocation.
- **The scheduler is a heuristic, not an optimiser.** Greedy + local search finds good, constraint-respecting schedules quickly and deterministically, but does not prove optimality; a constraint solver (e.g. OR-Tools CP-SAT) would be the next step if provably optimal timetables were required. Infeasible input is reported, not solved.
- **Moderation flags are statistics, not judgement.** A `|z| > 2` flag means "this examiner's mean is unusual relative to the cohort, given their sample size" — nothing more. It needs human review and context (class strength, subject difficulty) before any conclusion.
- **Known simplifications:** no password-reset flow, no file uploads, no multi-institution tenancy, times are stored as local date + time strings for a single timezone, and the web UI is intentionally plain server-rendered HTML/CSS.

Sensible next steps, in order: PostgreSQL + connection pooling, a scheduled outbox sender with a real email provider, password reset, then read caching for listings if traffic ever justifies it.
