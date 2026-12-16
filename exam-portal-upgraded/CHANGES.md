# What Changed — Original → Upgraded

This document explains how the portal evolved from its original version to the current one, area by area: what the original did, what the upgraded version does, and why. It is written to be explainable out loud — the honest story is "the domain model and one key concurrency idea were right; almost everything around them needed rebuilding."

## What was kept from the original

Not everything was thrown away. Three things carried over deliberately:

- **The domain model.** Courses → examinations → rubrics (with weightage) → examiner assignments → slots (date/time/room/capacity) → student bookings → evaluations → results, with Admin/Examiner/Student roles and admin-approval onboarding. That model was sound; the rebuild kept it and made its rules explicit and enforced.
- **The atomic seat decrement.** The original already took a seat with a conditional update (`available_seats = available_seats - 1 WHERE available_seats > 0`) instead of read-then-write, so two students couldn't both take the last seat. Most student projects get this wrong. It was kept, extended (slot flips to `Full` in the same statement, rowcount decides booked-vs-waitlisted), and wrapped in the transaction discipline described below.
- **The stack.** Flask + SQLite + Jinja templates + one CSS file, parameterised queries. The stack was never the problem — the structure and the missing safeguards were. No framework rewrite, no ORM, no frontend build step was introduced.

## Summary table

| Area | Original | Upgraded | Why |
|---|---|---|---|
| Passwords | Stored and compared in plaintext | Werkzeug hashing (scrypt) | A database leak must not hand out everyone's password |
| Secret key | Hardcoded `SECRET_KEY = 'East'` | From environment; loud warning on dev fallback | Anyone with the source could forge sessions |
| Schema | Drift: setup created `users.user_name`, app used `users.username`; pre-built `.db` shipped in the zip | One `app/schema.sql` as single source of truth; reproducible setup; no shipped DB | Fresh setup was broken; it only "worked" via the shipped database |
| Architecture | One ~1,800-line `main.py`, raw SQL in routes | App factory + blueprints + service layer + repository layer | Rules become testable; web and API share one core |
| CSRF / cookies | No CSRF protection; default cookie flags | Per-session token + constant-time compare on every POST; HttpOnly + SameSite=Lax (+ Secure behind HTTPS) | Forms were forgeable cross-site; session cookie was script-readable |
| Booking | Atomic seat decrement; full slot = dead end | Waitlist in join order + automatic promotion on cancellation, one-active-booking-per-exam enforced in DB | Full slots are normal in exams; students need a fair queue |
| State handling | Ad-hoc status strings and if-checks | Explicit state machines + CHECK constraints; illegal transitions rejected | "What moves are legal?" needs one answer |
| Conflicts | Not checked | Examiner overlap, room overlap, student overlap rejected; back-to-back allowed | Double-booked examiners/rooms/students are timetable corruption |
| Audit | None | Append-only audit log (DB triggers block UPDATE/DELETE), admin viewer | Workflow systems must answer "who did what, when?" |
| Notifications | None | In-app inbox + email outbox queue; SMTP only if configured; requests never block on mail | Approvals/promotions/results are useless if nobody hears about them |
| Rubrics | Defined with weightage but unused — evaluation stored one total `marks` | Criterion-wise scoring form, per-criterion storage, server-side weighted percentage, breakdown on results page | The rubric tables existed; now they mean something |
| Scheduling | Slots created manually, one by one | Auto-scheduling engine: greedy + local search, hard/soft constraints, preview → accept/discard | Turns manual timetabling into a defensible algorithm |
| API | None | `/api/v1` REST API, JWT bearer auth, consistent error format | A second surface proves the service layer is real |
| Analytics | None | Utilisation, examiner load (RANK), grade distribution, approval turnaround; statistical moderation report (z-scores) | Admins need operational visibility; moderation flags marking outliers for human review |
| Tests | None | 69 pytest tests incl. thread-race concurrency tests | Correctness claims need evidence |
| Deployment | Zip with a `.db` inside; no requirements file | `requirements.txt`, `.gitignore`, Dockerfile + Compose (gunicorn, DB volume, seed on first boot) | Reproducible run anywhere in one command |
| Docs | No README | README, this file, interview guide | A project nobody can run or explain doesn't count |

The sections below expand each row.

---

## Security

**Original:** passwords stored in plaintext and compared directly at login; `SECRET_KEY = 'East'` hardcoded in source; no CSRF protection; session cookies with framework defaults.

**Upgraded:** Werkzeug password hashing (scrypt) with `generate_password_hash` / `check_password_hash`; `SECRET_KEY` (and optional `JWT_SECRET`) read from the environment, with an insecure development fallback that prints a loud warning so local runs stay zero-setup but nobody deploys it unknowingly; hand-rolled CSRF (per-session token rendered into every form, validated before every POST with `hmac.compare_digest`); session cookies `HttpOnly` + `SameSite=Lax`, `Secure` enabled via env behind HTTPS, 8-hour lifetime; RBAC decorators on every blueprint plus ownership checks in the service layer; parameterised SQL everywhere (this last one the original already did right).

**Why:** these were credibility killers — the first things any reviewer finds. Plaintext passwords and a guessable secret key aren't minor issues; they invalidate every other claim about the system being safe to use. CSRF was hand-rolled rather than imported (Flask-WTF) because the mechanism is small, auditable in one file, and worth being able to explain; the JWT API is exempt because bearer tokens aren't ambient credentials.

## Schema

**Original:** schema drift — the setup script created `users.user_name` while the application queried `users.username`, so registering/logging in on a fresh database broke. The project only appeared to work because a pre-built `.db` file shipped inside the zip. No uniqueness guarantees on bookings beyond application code.

**Upgraded:** `app/schema.sql` is the single source of truth, applied idempotently at startup/`init-db`. `CHECK` constraints mirror the state machines' state sets. `UNIQUE(student_id, slot_id)` prevents duplicate booking rows; a **partial unique index** enforces one active booking (`Booked`/`Waitlisted`/`Evaluated`) per student per examination at the database level. Foreign keys are enforced on every connection, WAL journal mode is on, and indexes cover foreign keys and common lookups (slots by exam/date, bookings by slot/student, audit by time/entity). The database file is git-ignored and never shipped; demo data comes from an idempotent seed script with relative dates.

**Why:** "works on my machine because of a binary file in the zip" is not a setup. One schema file, reproducible from scratch, with the important invariants enforced by the database itself — so they hold even if application code has a bug — is the difference between a demo and a system.

## Architecture

**Original:** a single ~1,800-line `main.py`; routes contained raw SQL; business rules, HTTP handling, and queries interleaved.

**Upgraded:** Flask application factory (`create_app`) wiring config, database, services, and blueprints; five blueprints (`auth`, `admin`, `examiner`, `student`, `api`) that handle HTTP only; a **service layer** holding all business rules (state transitions, conflicts, booking/promotion, rubric maths, analytics, scheduling) with each state-changing operation in one transaction alongside its audit/notification writes; a **repository layer** as the only place SQL lives (parameterised raw SQL — deliberately no ORM, because the SQL is where the interesting guarantees are). Tests instantiate isolated apps against temporary databases through the same factory.

**Why:** separation is what made everything else possible — the API reuses services instead of duplicating rules, tests exercise real behaviour without HTTP, and a future PostgreSQL migration touches the repository layer rather than every route.

## Booking, waitlist, and conflicts

**Original:** atomic conditional seat decrement (kept — see above); a full slot simply refused further bookings; no waitlist; no overlap checking for examiners, rooms, or students; no database-level guard against a student booking the same examination twice.

**Upgraded:**

- **Waitlist with auto-promotion.** Booking a full slot joins a waitlist in join order. Cancelling a booked seat promotes — *in the same transaction* — the first waitlisted student without an overlapping confirmed booking; skipped students keep their position. Promotion re-takes the seat through the same conditional update, and audit + notification writes are part of the transaction, so the system never commits a half-promoted state.
- **Concurrency discipline.** Write operations run in `BEGIN IMMEDIATE` transactions (write lock taken up front, writers serialised, no mid-transaction lock-upgrade failures), with `busy_timeout` so racers queue instead of erroring. Verified by tests: 20 threads racing for 1 seat → exactly 1 `Booked`, 19 `Waitlisted` with unique positions; 25 threads / 5 seats likewise.
- **Conflict detection.** Examiner overlapping slots and room overlaps are rejected at slot creation; student overlapping confirmed bookings are rejected at booking. Overlap is the interval predicate `start < other_end AND other_start < end` — strict inequalities, so back-to-back slots are legal.
- **State machines.** User (`Pending → Active/Rejected`), Booking (`Booked → Cancelled/Evaluated`, `Waitlisted → Booked/Cancelled`), Slot (`Available ↔ Full → Closed`) are defined in one module; every transition is validated server-side and illegal moves are rejected with a clear error.

**Why:** full slots and cancellations are the normal case in examination operations, not edge cases. A waitlist that's fair (join order), safe (never oversells, never promotes into a clash), and atomic (no observable half-states) is the core workflow of the whole portal — and the part most worth being able to defend in depth.

## Audit log

**Original:** none. There was no record of who approved a user, cancelled a booking, or entered marks.

**Upgraded:** an `audit_log` table (actor, action, entity, description, timestamp) written **inside the same transaction** as every significant state change — approvals/rejections, bookings, cancellations, promotions, evaluations, slot closure, schedule acceptance — so history and state can never disagree. SQLite triggers `RAISE(ABORT, …)` on `UPDATE`/`DELETE`, making the log append-only at the database level. Admins browse it at Admin → Audit Log.

**Why:** approval workflows without an audit trail are unaccountable. "Who approved this account / changed this result, and when?" must have an answer that the application itself cannot rewrite.

## Notifications

**Original:** none — users had to keep checking pages to learn they'd been approved, promoted, or evaluated.

**Upgraded:** an in-app inbox (unread count in the header, mark-read actions) plus an `email_outbox` queue. Notification and queued-email rows are written in the business transaction; a separate CLI command (`flask --app run send-outbox`) delivers mail over SMTP **only if SMTP is configured** via environment variables. Without configuration, mail stays queued and the portal works fully.

**Why:** the outbox pattern keeps requests fast and reliable — a slow or dead mail server can never block or roll back a booking — while still guaranteeing the message is recorded. Email is deliberately optional infrastructure, not a hard dependency.

## Rubric evaluation

**Original:** rubrics existed in the schema with weightage, but evaluation stored a single total `marks` value; criterion-wise scoring was never used.

**Upgraded:** the evaluation form is generated from the examination's rubrics; per-criterion scores are stored in `evaluation_scores`; the weighted percentage — `100 × Σ(score/max × weight) / Σweight` — is computed server-side only. Weights need not sum to 100 (normalised by their actual total), and all-zero weights fall back to equal weighting instead of dividing by zero. Students see the criterion breakdown on their results page.

**Why:** a rubric that doesn't drive scoring is decoration. Criterion-level storage makes results explainable to students, recomputable for audits, and usable by the moderation report.

## Auto-scheduling engine

**Original:** slots were created manually, one at a time, with no conflict checking.

**Upgraded:** `app/scheduling/engine.py` — a pure-Python, deterministic (seeded) engine. Inputs: examinations (sessions needed, duration, capacity), examiners (department, max sessions, weekly availability), candidate windows/rooms, and the department rule (`any`/`same`/`different`). Method: greedy construction ordered by constrainedness with a cost function (examiner load + idle-gap penalty), then local-search examiner-reassignment moves that reduce load variance. Hard constraints (examiner/room overlap, availability, load cap, department rule) are never violated; soft goals (load balance, idle gaps) are optimised. Sessions that cannot be placed are reported as unscheduled **with reasons**. Admins preview the proposal with a constraint report (per-examiner loads, load stddev, idle-gap minutes), then accept (slots persisted in one transaction with a live conflict re-check) or discard. Proposals are stored in `schedule_proposals`.

**Why:** manual timetabling is the operational pain this domain actually has. A greedy + local-search heuristic is the standard, explainable answer at institutional scale — and it's honestly labelled a heuristic, not "AI scheduling" and not provably optimal.

## REST API

**Original:** web UI only.

**Upgraded:** `/api/v1` with JWT bearer auth (PyJWT, HS256, 1-hour expiry): `POST /auth/login`, `GET /examinations` (paginated), `GET /examinations/<id>/slots`, `POST /bookings` (Student, 201), `DELETE /bookings/<id>`, `GET /my/bookings`, `GET /my/results`. Consistent error shape `{"error": {"code", "message"}}` with proper status codes (400/401/403/404/409). The API calls the same services as the web UI — identical booking rules, waitlist behaviour, and audit logging.

**Why:** a second surface is the proof that the service layer is real and the rules live in one place. It also demonstrates API design basics — versioning, token auth, pagination, stable error codes — without a separate codebase.

## Analytics and statistical moderation

**Original:** no reporting.

**Upgraded:** an admin analytics page — slot utilisation %, examiner load with a `RANK()` window function, result distribution (grade bands per course), approval turnaround in hours — computed with SQL CTEs/aggregates and rendered as inline SVG charts (no JS library, no CDN). Plus a **statistical moderation report**: per-examiner mean/stddev of awarded percentages vs the cohort, z-score using the standard error of the mean, flagging `|z| > 2` with `n ≥ 5` for human review, explicitly labelled as statistics, not AI.

**Why:** admins running examinations need operational answers (which slots fill, who's overloaded, how long approvals take), and marking consistency is a real academic-integrity concern. A transparent z-score that anyone can recompute is the honest tool for it — a flag prompts review; it never claims to detect bias by itself.

## Tests

**Original:** no tests, no `requirements.txt`, no `.gitignore`.

**Upgraded:** 69 pytest tests, all passing (`python -m pytest`), run against isolated temporary databases through the real application factory: auth/RBAC/CSRF boundaries, state-machine legality, booking/waitlist/promotion/conflict rules, rubric maths edge cases, scheduler behaviour (feasible, infeasible-with-reasons, load balance, determinism), API contract, and thread-race concurrency (20 threads/1 seat, 25 threads/5 seats). `requirements.txt` pins Flask, Werkzeug, PyJWT, gunicorn, and pytest; `.gitignore` excludes databases, virtualenvs, and caches.

**Why:** the project's central claims — never oversell a seat, never promote into a clash, never violate a scheduling constraint — are exactly the kind that need executable evidence, not assertions in a README.

## Deployment

**Original:** a zip containing code and a live `.db` file; setup depended on that database; no documented way to run it.

**Upgraded:** two documented paths. Local: `python -m venv .venv`, `pip install -r requirements.txt`, `flask --app run seed-demo`, `python run.py` → `http://127.0.0.1:5000`. Docker: `docker compose up --build` → `http://localhost:8000`, gunicorn with 2 workers, database on a named volume, demo data seeded on first boot, `SECRET_KEY` via environment. Seed data is synthetic, idempotent, and uses relative dates so the demo never goes stale.

**Why:** reproducibility is part of correctness. Anyone should be able to clone, run one or two commands, and see the same system the tests verify.

## Documentation

**Original:** no README.

**Upgraded:** [README.md](README.md) (features, architecture diagram, quickstart, demo accounts, API reference, configuration, design decisions, honest limitations), this [CHANGES.md](CHANGES.md), and [INTERVIEW_GUIDE.md](INTERVIEW_GUIDE.md) (pitch, deep dives, likely questions, demo script, red lines).

**Why:** a project that can't be run from its README or explained by its owner doesn't demonstrate engineering, however good the code is. The documentation is also deliberately honest about limits — synthetic data, no real users, SQLite's write-serialisation ceiling, heuristic scheduling, statistics-not-ML moderation — because overstated claims collapse under the first follow-up question.
