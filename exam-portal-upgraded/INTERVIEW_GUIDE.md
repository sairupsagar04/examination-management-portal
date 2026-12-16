# Interview Guide — Examination Management Portal

How to talk about this project honestly and in depth. Everything below describes the code as built. The goal is not to sound bigger than the project is — it is to be able to go one level deeper than any question, and to say "that part isn't built, and here's how I'd do it" without flinching.

---

## 30-second pitch

> "It's a workflow-driven examination operations platform. Registration goes through an admin approval workflow; admins set up courses, examinations, and rubrics and assign examiners; examiners publish capacity-limited slots; students book slots — with a waitlist and automatic promotion when someone cancels; examiners evaluate against the rubric, criterion by criterion; and every state change is written to an append-only audit log. Underneath, it's Flask with a service layer and raw-SQL repositories on SQLite, explicit state machines for users, bookings, and slots, a greedy-plus-local-search auto-scheduler, and a JWT REST API next to the web UI. The part I care most about is that booking stays correct under concurrency — there's a test where 20 threads race for one seat and exactly one wins."

Do not pitch it as "a CRUD portal for exams." The workflow framing — approvals, RBAC, state machines, audit trail, notifications — is the accurate description and the interesting one.

## 2-minute architecture walkthrough

Walk top-down, one sentence per layer:

1. **Two surfaces, one core.** Server-rendered Jinja pages for Admin/Examiner/Student, and a `/api/v1` REST API with JWT bearer auth. Both call the same service layer, so business rules can't drift between surfaces.
2. **Blueprints are HTTP-only.** `auth`, `admin`, `examiner`, `student`, `api`. They parse input, check role via decorators, call a service, render. No raw SQL in routes.
3. **Service layer owns the rules.** State-machine validation, conflict detection, booking/waitlist/promotion, rubric maths, scheduling orchestration, analytics. A state-changing operation runs in one transaction together with its audit and notification writes — all-or-nothing.
4. **Repository layer owns the SQL.** Parameterised raw SQL, one module per aggregate. This is where the conditional seat update, overlap predicates, and analytics queries live — visible and reviewable, not hidden behind an ORM.
5. **SQLite, configured deliberately.** WAL mode so readers don't block the writer, `foreign_keys = ON` on every connection, `busy_timeout` so concurrent writers queue instead of erroring, and `BEGIN IMMEDIATE` write transactions. The schema is one file, `app/schema.sql` — CHECK constraints mirror the state machines, a partial unique index enforces one active booking per student per exam, and triggers make the audit log append-only.
6. **Two algorithmic pieces.** The auto-scheduling engine (pure Python: greedy construction + local search, hard vs soft constraints, honest infeasibility reporting) and the statistical moderation report (per-examiner z-scores vs the cohort — statistics, not ML, and labelled that way).
7. **Verified by tests.** 69 pytest tests through the real stack, including thread-race concurrency tests. Demo data is synthetic and seeded idempotently; Docker Compose runs the whole thing with gunicorn.

If asked "why is it structured like this?" — the honest answer: the original was one ~1,800-line file with SQL in routes. Splitting HTTP / rules / SQL is what made the workflow rules testable and the two surfaces consistent.

---

## Deep dives you can whiteboard

### 1. Booking concurrency — how the last seat is never sold twice

Draw two students, one seat, and show where a naive implementation breaks:

```
Naive (broken):   read available_seats (=1) → both see 1 → both insert booking → oversold
```

Then the actual mechanism, which has two parts solving two different problems:

**Part A — atomic conditional UPDATE (prevents overselling).** The seat is not read-then-written. It is taken with one statement that decrements `available_seats` *only where `available_seats > 0`*, flipping the slot status to `Full` in the same statement. The code checks the rowcount: 1 means "you got the seat", 0 means "someone else did — join the waitlist". The condition is evaluated by the database at write time, so there is no window between checking and taking. (This atomic-decrement idea was in the original project; it was the best thing in it and it was kept.)

**Part B — `BEGIN IMMEDIATE` transaction (keeps the whole operation consistent).** Booking is more than the decrement: booking row + audit entry + notification (+ waitlist position if full). All of it runs in one write transaction that takes SQLite's write lock *up front*, serialising writers. Why up front? SQLite's default deferred transaction starts as a reader and upgrades to writer on first write; two transactions can both read successfully, then one fails to upgrade with "database is locked" *after* doing partial work. `BEGIN IMMEDIATE` removes that upgrade deadlock: writers queue at the door (with `busy_timeout` giving them time to wait) instead of colliding mid-operation.

Sequence to draw:

```
Student A ─┐
Student B ─┼─► BEGIN IMMEDIATE (one at a time; the other waits)
           │    conditional UPDATE … WHERE available_seats > 0
           │      A: rowcount 1 → booking = Booked
           │      B: rowcount 0 → booking = Waitlisted, position = next in join order
           │    audit row + notification, same transaction
           └─► COMMIT (lock released, next writer proceeds)
```

Evidence: the concurrency test fires 20 threads at a 1-seat slot → exactly 1 `Booked`, 19 `Waitlisted`, unique positions; and 25 threads at 5 seats → exactly 5 `Booked`. Losers get a clean waitlist outcome, not an error page.

### 2. Waitlist promotion — the cancellation transaction

Cancelling is where the subtle bugs live, so be able to narrate the whole transaction:

1. Validate the transition: booking must be `Booked` or `Waitlisted` → `Cancelled` (state machine rejects cancelling an `Evaluated` booking, double-cancelling, etc.). Ownership check: students cancel only their own.
2. If the cancelled booking was `Waitlisted`, no seat frees up — just mark cancelled and renumber/leave positions; done.
3. If it was `Booked`, a seat frees. In the **same transaction**: increment `available_seats` (slot may flip `Full → Available`), then scan the waitlist **in join order** and promote the first student who has **no overlapping confirmed booking** for that time. A waitlisted student who has since booked an overlapping exam is *skipped, not removed* — they keep their position for the next opening.
4. Promotion is a state transition `Waitlisted → Booked`, validated by the state machine, and the seat is re-taken through the same conditional update — so promotion can never oversell either.
5. Audit rows (cancellation, promotion) and the promoted student's notification (+ queued email) are written in the same transaction. If anything fails, everything rolls back: you can never observe "seat freed but nobody promoted" or "promoted but not notified" as a committed state.

Why skipping matters (good follow-up answer): strict head-of-line blocking would leave a seat empty because the first waitlisted student now has a clash; silently dropping them would be unfair. Skip-and-keep-position is the defensible middle.

Also note the database backstop: a partial unique index guarantees one active booking (`Booked`/`Waitlisted`/`Evaluated`) per student per examination even if application code had a bug — defence in depth, rules in both layers.

### 3. State machines

Draw these three; they're small enough to reproduce from memory:

```
User:     Pending ──approve──► Active
          Pending ──reject───► Rejected        (terminal)

Booking:  (create) ──► Booked ──evaluate──► Evaluated   (terminal)
          (create) ──► Waitlisted ──promote──► Booked
          Booked / Waitlisted ──cancel──► Cancelled     (terminal for that row;
                                                          student may book afresh)
Slot:     Available ──last seat taken──► Full
          Full ──seat freed──► Available
          Available / Full ──closed by admin/examiner──► Closed  (terminal)
```

Key points: every status change in the codebase goes through `assert_transition` in `app/state_machines.py`, so "what moves are legal?" has exactly one answer instead of scattered if-checks; illegal moves raise a domain error with a clear message (and a 409 on the API). The schema's `CHECK` constraints enforce the *set of states*; the state machine enforces the *legal moves between them*. Both layers, on purpose.

### 4. The auto-scheduling engine

**Problem:** given examinations (sessions needed, duration, capacity), examiners (department, max sessions, weekly availability), and candidate windows/rooms, produce slots that respect every hard constraint and are reasonably balanced.

**Hard constraints (never violated, checked before any placement is accepted):** no examiner overlap, no room overlap, examiner only inside their availability, per-examiner load cap, department rule (`any`/`same`/`different`, configurable).

**Soft goals (optimised, not guaranteed):** balanced examiner load, small idle gaps between an examiner's sessions.

**Algorithm — two phases:**

1. **Greedy construction, most-constrained first.** Examinations are ordered by constrainedness (fewest feasible examiner/window options first) — the classic heuristic that avoids painting yourself into a corner where the last exam has nowhere to go. Each session is placed at the feasible option with the lowest cost, where cost combines the examiner's current load and the idle-gap penalty the placement would create.
2. **Local search.** Repeatedly try examiner-reassignment moves (move a session to a different eligible examiner) and keep moves that reduce load variance without breaking any hard constraint, until no improving move is found or the iteration budget runs out.

**Honesty properties:** deterministic (fixed seed → same input, same proposal, so it's testable and reproducible); infeasible sessions are returned in an `unscheduled` list **with reasons** instead of being forced in or silently dropped; and nothing is persisted until an admin reviews the preview (loads, load stddev, idle-gap minutes) and accepts — acceptance re-checks conflicts against the live database inside one transaction, because the world may have changed since the proposal was generated. The proposal itself is stored in `schedule_proposals`.

**Complexity intuition (say it plainly):** construction is roughly *sessions × candidate placements*, each placement checked against the examiner's and room's existing sessions — fine for institutional sizes (tens of exams, tens of examiners). Local search is bounded by its iteration budget. This is a heuristic: it finds good feasible schedules fast, it does not prove optimality. If optimality mattered, the next step would be a constraint solver like OR-Tools CP-SAT — and you'd say exactly that.

**Why not just backtracking / why not ML?** Backtracking can explode combinatorially and still needs a cost model for balance; greedy + local search is the standard, explainable approach for timetabling at this scale. There is no training data and no prediction problem here — it's constrained optimisation, and calling it "AI scheduling" would be dishonest.

### 5. Rubric weighting maths

The evaluation form is generated from the examination's rubrics; the examiner enters a raw score per criterion; the server computes:

```
percentage = 100 × Σ (score_i / max_i × weight_i) / Σ weight_i
```

- Normalising each criterion by its own max means criteria with different maxima (10 vs 20) combine correctly.
- Dividing by the *actual* total weight means weights needn't sum to 100 — 2/3/5 ≡ 20/30/50. Admins can't break the maths by entering weights that sum to 90.
- All-zero weights → equal weighting (avoids division by zero; the only sensible interpretation).
- Per-criterion scores are stored in `evaluation_scores`, so the student's results page shows the breakdown and any total can be recomputed and audited. The client never submits a total — totals are computed server-side only, so a tampered form can't inflate a result.

### 6. Statistical moderation — the z-score, explained without hand-waving

For each examiner with at least 5 evaluations: compare their mean awarded percentage against the cohort mean, scaled by the **standard error of the mean**:

```
z = (examiner_mean − cohort_mean) / (cohort_stddev / √n)
```

- The denominator shrinks as `n` grows: with many evaluations, even a small mean difference is statistically meaningful; with few, the same difference is probably noise. That's why the flag needs both `|z| > 2` (roughly, outside the ~95% range expected by chance) **and** `n ≥ 5`.
- A flag means "unusual relative to the cohort, given sample size — a human should look." It does **not** mean biased marking: a small strong class, an easier paper, or a different subject mix can all produce a legitimate flag. The UI says this explicitly.
- It is descriptive statistics over data the portal already has. Not ML, not AI, no model, no training. If an interviewer pushes "so it's just a z-score?" — yes, exactly, and that's why it's defensible: every number on that page can be recomputed by hand.

---

## Security story (tell it as layers)

- **Passwords:** Werkzeug hashing (scrypt), never plaintext, never compared directly. (The original stored plaintext — fixing that was non-negotiable; see CHANGES.md.)
- **Secrets:** `SECRET_KEY` (and optional `JWT_SECRET`) from environment variables. Unset → insecure dev fallback **with a loud warning**, so zero-setup local runs work but nobody deploys the fallback by accident.
- **Sessions:** `HttpOnly` (JavaScript can't read the cookie → XSS can't steal it), `SameSite=Lax` (blunts cross-site POSTs), `Secure` behind HTTPS via env flag, 8-hour lifetime.
- **CSRF:** per-session token in a hidden field on every form, validated before every POST with constant-time comparison (`hmac.compare_digest`, so timing doesn't leak the token). Hand-rolled deliberately — small enough to audit in one file, one less dependency. The API is exempt because bearer tokens aren't ambient credentials.
- **Authorisation:** RBAC decorators per blueprint *plus* ownership checks in services (own bookings only, own slots only). Role checks alone aren't enough; object-level checks are where real systems leak.
- **Injection:** parameterised SQL everywhere in the repository layer; no string-built queries.
- **Auditability:** append-only audit log enforced by database triggers — even someone with direct DB access can't UPDATE/DELETE history without the database refusing. (They could drop the trigger with enough privilege; the point is tampering can't happen silently through the application or by accident.)
- **Honest gaps:** no password-reset flow, no rate limiting on login, no MFA. Name them before they ask; they're roadmap items, not surprises.

---

## Likely questions, with honest model answers

**"What happens if 10,000 students book at once?"**
Correctness first: the conditional UPDATE + `BEGIN IMMEDIATE` serialisation means seats can't be oversold no matter how many requests race — that's proven by the 20-threads/1-seat test, and the mechanism doesn't change with more threads, only the queue length does. Throughput is the honest limit: SQLite serialises writers, so 10,000 simultaneous booking writes would queue and some would time out. The scale path is PostgreSQL (row-level locking with `SELECT … FOR UPDATE`, or the same conditional UPDATE — it ports unchanged), a connection pool, multiple stateless app servers behind a load balancer, and read replicas/cache for slot listings, which are read-heavy. I have not load-tested 10,000 users and won't claim otherwise; I've verified correctness under races and I know which component saturates first.

**"How do you prevent double-booking / cheating the system?"**
Four layers: (1) `UNIQUE(student_id, slot_id)` — no duplicate booking row for the same slot; (2) a partial unique index — one *active* booking per student per examination across all its slots; (3) server-side checks — overlapping confirmed bookings rejected, state machine rejects illegal transitions, ownership checks on cancel/evaluate; (4) totals computed server-side from per-criterion scores, so the client can't submit its own marks. And every change lands in the append-only audit log, so abuse is at least visible after the fact.

**"Why SQLite and not PostgreSQL? What's the migration path?"**
SQLite fits the actual deployment shape: one institution, one server, modest write rate, zero database administration, and it still gives transactions, constraints, triggers, and window functions. Choosing Postgres on day one would have been resume-driven, not requirement-driven. The migration path is contained because all SQL lives in the repository layer: swap the connection management for a pool, `BEGIN IMMEDIATE` becomes a normal transaction with row locks, and the schema ports almost verbatim (the conditional UPDATE, partial index, and CHECK constraints all exist in Postgres). The trigger syntax and date handling are the main translation work.

**"What was the hardest bug / design decision?"**
Two honest candidates — pick the one you can narrate best:
- *Schema drift in the original:* `database.py` created `users.user_name` while the app queried `users.username`, so a fresh setup broke registration/login — the project only "worked" because a pre-built `.db` shipped in the zip. Lesson: one schema file as the single source of truth, setup reproducible from scratch, never ship a database binary as your setup instructions.
- *Waitlist promotion:* the naive version (on cancel, promote waitlist position 1) breaks when that student has since booked an overlapping exam, and doing promotion as a separate step after cancellation leaves a window where the seat is free for a new booking to snatch. The fix — same transaction, scan in join order, skip-but-keep-position on conflict, re-take the seat through the conditional update, audit + notify atomically — is the most carefully designed transaction in the system.

**"How does the audit log work?"**
Every state-changing service operation inserts an audit row (actor, action, entity type/id, description, timestamp) **inside the same transaction** as the change, so there's no state change without its audit row and no audit row for a rolled-back change. The table is append-only at the database level: triggers `RAISE(ABORT)` on UPDATE and DELETE. Admins browse it in the UI. It's an application-level audit trail, not a WORM store — someone with full DB admin rights could defeat it, which is true of most systems; the guarantee is that the application itself can never rewrite history.

**"What if an examiner cancels / a slot has to close?"**
Slots have a `Closed` terminal state; closing a slot (admin or the owning examiner) stops new bookings and is audit-logged. Be honest about the current boundary: closing does not automatically reassign booked students to another slot or mass-notify-and-rebook them — that's a workflow gap I'd build next (notify affected students, offer alternative slots, release their one-active-booking constraint so they can rebook). Don't improvise a feature that isn't there.

**"How does API auth work?"**
`POST /api/v1/auth/login` verifies credentials through the same auth service as the web login (so pending/rejected users are refused identically) and returns a JWT signed HS256 with `JWT_SECRET` (falling back to `SECRET_KEY`), carrying user id, username, role, and student/examiner ids, expiring in 1 hour. Requests send it as a bearer token; a decorator verifies signature and expiry (401 for missing/expired/invalid, with distinct error codes) and enforces role where required (403). The decoded claims become the same "actor" the web layer uses, so services can't tell which surface called them. Stateless — no server session — which is also why CSRF doesn't apply. Known simplification: no refresh tokens or revocation list; a leaked token is valid until expiry, mitigated by the short lifetime.

**"What's your testing strategy?"**
69 pytest tests through the real stack — isolated temp database per test via the app factory, no mocking of our own layers. Coverage is risk-ordered: auth/RBAC/CSRF boundaries, state-machine legality, booking/waitlist/conflict rules, rubric maths edge cases (weights not summing to 100, all-zero weights), scheduler (feasible, infeasible-with-reasons, load balance, determinism), API contract (status codes, error shape), and thread-race concurrency. The concurrency tests are the ones I'd show first: they test the property the whole design exists to guarantee.

**"What would you build next?"**
In order: (1) slot-closure workflow — notify and rebook affected students; (2) password reset + login rate limiting; (3) PostgreSQL + pooling when write concurrency demands it; (4) scheduled outbox sender with a real email provider (today it's a CLI command, SMTP only if configured); (5) read caching for slot listings if traffic justified it. Each is a response to a named limitation, not a feature for its own sake.

**"How would this scale?"**
Stateless app tier first (the API already is; web sessions are signed cookies), PostgreSQL with row locks and a pool, read replicas or a cache for listings/analytics, email fully out-of-band via the outbox pattern that's already in place, and the scheduler run as a background job if instance sizes grew. The booking correctness mechanism — conditional update under a lock — is the same at every scale; what changes is how much parallelism the database allows around it.

---

## What was deliberately NOT built (and why)

- **No chatbot, no "AI" features, no fake ML.** There's no training data and no prediction problem in this domain. The moderation report is labelled statistics; the scheduler is labelled a heuristic. Decoration that can't be defended line-by-line is a liability in this interview, not an asset.
- **No microservices.** One institution, one deployable, one database. Splitting it would add network failure modes and distributed-transaction problems (booking + audit + notification atomicity is *easy* in one transaction and hard across services) for zero benefit at this scale. The internal layering (blueprints/services/repositories) is where the modularity lives.
- **No React/SPA rewrite.** Server-rendered Jinja + one CSS file, no CDN, runs offline. The interesting problems here are workflow and concurrency, not frontend state management; a SPA would have consumed the time those deserved. The REST API exists if a richer client is ever needed.
- **No ORM.** The SQL *is* the interesting part — conditional updates, partial indexes, overlap predicates, window functions. Explicit SQL in a repository layer keeps it visible and parameterised.

If asked "isn't that just because you didn't have time?" — partly, and that's fine to admit; the point is the priorities were chosen, and you can say what you'd do with more time and in what order.

## Red lines — never claim

- **No users, no scale, no deployment** that doesn't exist. Seed data is synthetic; say so unprompted. Concurrency tests prove correctness, not throughput.
- **No ML/AI.** Moderation = z-score statistics. Scheduler = greedy + local search heuristic. Use those words.
- **No optimality** for the scheduler, **no bias verdicts** from moderation flags.
- **If asked about a part you didn't write or don't remember:** explain what it does and why it's there, then say plainly that you'd need to look at the code for the detail. That answer builds more trust than a confident bluff — at this level they *will* find the edge of your knowledge; the goal is for the edge to be honest, not hidden.
- **Don't disparage the original project.** It had a genuinely good atomic seat-decrement and a sound domain model. The story is "I kept what was right and rebuilt what wasn't," which is also simply true.

---

## 5-minute demo script

Seed first (`flask --app run seed-demo`), have three browser profiles/incognito windows ready (admin, student, examiner) to avoid login/logout churn. Narrate the *rule* being demonstrated at each step, not just the click.

1. **Approval workflow (45s).** Log in as `admin` / `Admin@123` → **Approvals**: `new.student` and `prof.new` are Pending. Approve `new.student`. Point out: registration alone grants nothing; Pending users cannot log in; the approval is audit-logged.
2. **Waitlist (60s).** As student `sara` / `Student@123`, open **My Bookings**: she's Waitlisted position 1 for the full EC201 slot (capacity 2, booked by rohan and ananya). Mention the one-active-booking-per-exam rule — she can't also book another EC201 slot while waitlisted.
3. **Promotion (60s).** As `rohan`, cancel the EC201 booking. Switch back to `sara`: booking is now `Booked`, and there's an unread notification — promotion happened inside the cancellation transaction, not by a cron job or manual admin action.
4. **Rubric evaluation (60s).** As `prof.iyer` (EC201 examiner) — or any examiner with a booked student — open **Bookings → Evaluate**: the form is generated from the exam's rubrics; enter criterion scores and submit. As the student, open **Results** to show the criterion breakdown and server-computed weighted percentage.
5. **Analytics + moderation (45s).** As admin → **Analytics**: utilisation, examiner load ranking, grade distribution, approval turnaround. Then **Moderation**: per-examiner z-scores, the `|z| > 2, n ≥ 5` flag rule, and the "statistics, not AI — human review" labelling. (Seeded past evaluations give these pages real signal, including one examiner trending lenient.)
6. **Scheduler (60s).** As admin → **Scheduler**: generate a proposal; show the preview — placed sessions, per-examiner loads, load stddev, idle gaps, and any unscheduled sessions with reasons. Accept it: slots persist in one transaction with a conflict re-check. (Or discard, if you don't want to mutate the demo data — say why either way.)
7. **Audit log (30s).** As admin → **Audit Log**: every action from the last five minutes is there — approval, cancellation, promotion, evaluation, schedule acceptance — with actor and timestamp. Close with: "and the table itself refuses UPDATE/DELETE; history is append-only at the database level."

If time is cut short, steps 2–3 (waitlist promotion) and 7 (audit) are the two to protect — they're the workflow story in miniature.
