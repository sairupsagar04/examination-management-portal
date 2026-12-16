-- Examination Management Portal schema.
-- This file is the single source of truth for the database structure.
-- (The original project had schema drift: database.py created users.user_name
-- while the app used users.username, so a fresh setup broke. That class of bug
-- is designed out by keeping exactly one schema definition, applied by
-- app/db.py:init_db and scripts/seed_demo.py.)
--
-- Conventions:
--   * Dates are ISO strings 'YYYY-MM-DD', times 'HH:MM' (24h). Lexicographic
--     comparison then equals chronological comparison, which keeps overlap
--     queries simple and index-friendly.
--   * Status columns have CHECK constraints mirroring app/state_machines.py.
--   * Business invariants that must hold even under concurrency live in the
--     database (UNIQUE / partial indexes), not only in Python.

PRAGMA foreign_keys = ON;

-- ---------------------------------------------------------------- users ---
CREATE TABLE IF NOT EXISTS users (
    user_id       INTEGER PRIMARY KEY AUTOINCREMENT,
    username      TEXT NOT NULL UNIQUE,
    password_hash TEXT NOT NULL,               -- werkzeug hash, never plaintext
    role          TEXT NOT NULL CHECK (role IN ('Admin', 'Examiner', 'Student')),
    status        TEXT NOT NULL DEFAULT 'Pending'
                  CHECK (status IN ('Pending', 'Active', 'Rejected')),
    created_at    TEXT NOT NULL DEFAULT (datetime('now')),
    approved_at   TEXT,
    approved_by   INTEGER REFERENCES users(user_id)
);

CREATE TABLE IF NOT EXISTS students (
    student_id INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id    INTEGER NOT NULL UNIQUE REFERENCES users(user_id) ON DELETE CASCADE,
    name       TEXT NOT NULL,
    email      TEXT NOT NULL UNIQUE,
    department TEXT NOT NULL DEFAULT ''
);

CREATE TABLE IF NOT EXISTS examiners (
    examiner_id     INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id         INTEGER NOT NULL UNIQUE REFERENCES users(user_id) ON DELETE CASCADE,
    name            TEXT NOT NULL,
    email           TEXT NOT NULL UNIQUE,
    department      TEXT NOT NULL DEFAULT '',
    max_weekly_load INTEGER NOT NULL DEFAULT 10 CHECK (max_weekly_load > 0)
);

-- Weekly availability windows, used by the auto-scheduling engine.
CREATE TABLE IF NOT EXISTS examiner_availability (
    availability_id INTEGER PRIMARY KEY AUTOINCREMENT,
    examiner_id     INTEGER NOT NULL REFERENCES examiners(examiner_id) ON DELETE CASCADE,
    weekday         INTEGER NOT NULL CHECK (weekday BETWEEN 0 AND 6),  -- 0 = Monday
    start_time      TEXT NOT NULL,
    end_time        TEXT NOT NULL,
    CHECK (end_time > start_time)
);

-- -------------------------------------------------------------- catalog ---
CREATE TABLE IF NOT EXISTS courses (
    course_id   INTEGER PRIMARY KEY AUTOINCREMENT,
    course_code TEXT NOT NULL UNIQUE,
    course_name TEXT NOT NULL,
    department  TEXT NOT NULL DEFAULT '',
    description TEXT NOT NULL DEFAULT '',
    status      TEXT NOT NULL DEFAULT 'Active' CHECK (status IN ('Active', 'Archived'))
);

CREATE TABLE IF NOT EXISTS examinations (
    exam_id     INTEGER PRIMARY KEY AUTOINCREMENT,
    course_id   INTEGER NOT NULL REFERENCES courses(course_id),
    exam_name   TEXT NOT NULL,
    exam_type   TEXT NOT NULL DEFAULT 'Theory'
                CHECK (exam_type IN ('Theory', 'Practical', 'Viva', 'Project')),
    description TEXT NOT NULL DEFAULT '',
    status      TEXT NOT NULL DEFAULT 'Active' CHECK (status IN ('Active', 'Archived')),
    created_at  TEXT NOT NULL DEFAULT (datetime('now'))
);

CREATE TABLE IF NOT EXISTS examination_rubrics (
    rubric_id      INTEGER PRIMARY KEY AUTOINCREMENT,
    exam_id        INTEGER NOT NULL REFERENCES examinations(exam_id) ON DELETE CASCADE,
    criterion_name TEXT NOT NULL,
    maximum_marks  REAL NOT NULL CHECK (maximum_marks > 0),
    weightage      REAL NOT NULL DEFAULT 0 CHECK (weightage >= 0),
    description    TEXT NOT NULL DEFAULT ''
);

-- Which examiners may conduct which examinations.
CREATE TABLE IF NOT EXISTS examiner_examinations (
    assignment_id INTEGER PRIMARY KEY AUTOINCREMENT,
    examiner_id   INTEGER NOT NULL REFERENCES examiners(examiner_id) ON DELETE CASCADE,
    exam_id       INTEGER NOT NULL REFERENCES examinations(exam_id) ON DELETE CASCADE,
    UNIQUE (examiner_id, exam_id)
);

-- ---------------------------------------------------------------- slots ---
CREATE TABLE IF NOT EXISTS examination_slots (
    slot_id         INTEGER PRIMARY KEY AUTOINCREMENT,
    exam_id         INTEGER NOT NULL REFERENCES examinations(exam_id),
    examiner_id     INTEGER NOT NULL REFERENCES examiners(examiner_id),
    room            TEXT NOT NULL DEFAULT '',
    exam_date       TEXT NOT NULL,
    start_time      TEXT NOT NULL,
    end_time        TEXT NOT NULL,
    max_capacity    INTEGER NOT NULL CHECK (max_capacity > 0),
    available_seats INTEGER NOT NULL CHECK (available_seats >= 0),
    status          TEXT NOT NULL DEFAULT 'Available'
                    CHECK (status IN ('Available', 'Full', 'Closed')),
    created_at      TEXT NOT NULL DEFAULT (datetime('now')),
    CHECK (end_time > start_time),
    CHECK (available_seats <= max_capacity)
);

-- ------------------------------------------------------------- bookings ---
CREATE TABLE IF NOT EXISTS bookings (
    booking_id        INTEGER PRIMARY KEY AUTOINCREMENT,
    student_id        INTEGER NOT NULL REFERENCES students(student_id),
    slot_id           INTEGER NOT NULL REFERENCES examination_slots(slot_id),
    -- exam_id is denormalised from the slot so the partial unique index below
    -- can enforce "one active booking per student per exam" in the database.
    exam_id           INTEGER NOT NULL REFERENCES examinations(exam_id),
    status            TEXT NOT NULL DEFAULT 'Booked'
                      CHECK (status IN ('Booked', 'Waitlisted', 'Cancelled', 'Evaluated')),
    waitlist_position INTEGER,  -- set only while Waitlisted; order = join order
    created_at        TEXT NOT NULL DEFAULT (datetime('now')),
    updated_at        TEXT NOT NULL DEFAULT (datetime('now')),
    UNIQUE (student_id, slot_id)
);

-- One active (Booked / Waitlisted / Evaluated) booking per student per exam.
-- Cancelled rows are excluded so a student may re-book after cancelling.
CREATE UNIQUE INDEX IF NOT EXISTS one_active_booking_per_exam
    ON bookings (student_id, exam_id)
    WHERE status IN ('Booked', 'Waitlisted', 'Evaluated');

-- ----------------------------------------------------------- evaluation ---
CREATE TABLE IF NOT EXISTS evaluations (
    evaluation_id INTEGER PRIMARY KEY AUTOINCREMENT,
    booking_id    INTEGER NOT NULL UNIQUE REFERENCES bookings(booking_id),
    examiner_id   INTEGER NOT NULL REFERENCES examiners(examiner_id),
    total_marks   REAL NOT NULL,   -- sum of criterion marks
    max_marks     REAL NOT NULL,   -- sum of criterion maximums
    percentage    REAL NOT NULL,   -- weightage-normalised percentage, 0..100
    remarks       TEXT NOT NULL DEFAULT '',
    created_at    TEXT NOT NULL DEFAULT (datetime('now'))
);

CREATE TABLE IF NOT EXISTS evaluation_scores (
    score_id      INTEGER PRIMARY KEY AUTOINCREMENT,
    evaluation_id INTEGER NOT NULL REFERENCES evaluations(evaluation_id) ON DELETE CASCADE,
    rubric_id     INTEGER NOT NULL REFERENCES examination_rubrics(rubric_id),
    marks_awarded REAL NOT NULL CHECK (marks_awarded >= 0),
    UNIQUE (evaluation_id, rubric_id)
);

-- ------------------------------------------------- audit + notification ---
-- Append-only audit trail: every state change writes one row. Triggers below
-- make UPDATE/DELETE fail at the database level, not just by convention.
CREATE TABLE IF NOT EXISTS audit_log (
    audit_id    INTEGER PRIMARY KEY AUTOINCREMENT,
    actor_user_id INTEGER REFERENCES users(user_id),  -- NULL = system action
    actor_label TEXT NOT NULL,                        -- denormalised for display
    action      TEXT NOT NULL,                        -- e.g. booking.created
    entity_type TEXT NOT NULL,                        -- e.g. booking
    entity_id   INTEGER,
    summary     TEXT NOT NULL,                        -- human-readable old -> new
    created_at  TEXT NOT NULL DEFAULT (datetime('now'))
);

CREATE TRIGGER IF NOT EXISTS audit_log_no_update
BEFORE UPDATE ON audit_log
BEGIN
    SELECT RAISE(ABORT, 'audit_log is append-only');
END;

CREATE TRIGGER IF NOT EXISTS audit_log_no_delete
BEFORE DELETE ON audit_log
BEGIN
    SELECT RAISE(ABORT, 'audit_log is append-only');
END;

CREATE TABLE IF NOT EXISTS notifications (
    notification_id INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id    INTEGER NOT NULL REFERENCES users(user_id) ON DELETE CASCADE,
    title      TEXT NOT NULL,
    body       TEXT NOT NULL DEFAULT '',
    is_read    INTEGER NOT NULL DEFAULT 0 CHECK (is_read IN (0, 1)),
    created_at TEXT NOT NULL DEFAULT (datetime('now'))
);

-- Outbound email queue. Requests only enqueue; a separate dispatch step
-- (flask send-outbox) delivers via SMTP when configured. Requests never block
-- on mail, and nothing is lost if SMTP is down.
CREATE TABLE IF NOT EXISTS email_outbox (
    outbox_id  INTEGER PRIMARY KEY AUTOINCREMENT,
    to_email   TEXT NOT NULL,
    subject    TEXT NOT NULL,
    body       TEXT NOT NULL,
    status     TEXT NOT NULL DEFAULT 'Queued'
               CHECK (status IN ('Queued', 'Sent', 'Failed')),
    created_at TEXT NOT NULL DEFAULT (datetime('now')),
    sent_at    TEXT
);

-- ------------------------------------------------------------- scheduler --
-- A generated schedule is stored as a proposal first; the admin previews it
-- and explicitly accepts (slots are created in one transaction) or discards.
CREATE TABLE IF NOT EXISTS schedule_proposals (
    proposal_id INTEGER PRIMARY KEY AUTOINCREMENT,
    created_by  INTEGER NOT NULL REFERENCES users(user_id),
    payload_json TEXT NOT NULL,
    status      TEXT NOT NULL DEFAULT 'Proposed'
                CHECK (status IN ('Proposed', 'Accepted', 'Discarded')),
    created_at  TEXT NOT NULL DEFAULT (datetime('now'))
);

CREATE TABLE IF NOT EXISTS portal_settings (
    key   TEXT PRIMARY KEY,
    value TEXT NOT NULL
);

-- ---------------------------------------------------------------- indexes --
CREATE INDEX IF NOT EXISTS idx_slots_exam_date   ON examination_slots (exam_id, exam_date);
CREATE INDEX IF NOT EXISTS idx_slots_examiner    ON examination_slots (examiner_id, exam_date);
CREATE INDEX IF NOT EXISTS idx_slots_date_status ON examination_slots (exam_date, status);
CREATE INDEX IF NOT EXISTS idx_bookings_slot     ON bookings (slot_id, status);
CREATE INDEX IF NOT EXISTS idx_bookings_student  ON bookings (student_id, status);
CREATE INDEX IF NOT EXISTS idx_audit_created     ON audit_log (created_at);
CREATE INDEX IF NOT EXISTS idx_audit_entity      ON audit_log (entity_type, entity_id);
CREATE INDEX IF NOT EXISTS idx_notifications_user ON notifications (user_id, is_read);
CREATE INDEX IF NOT EXISTS idx_rubrics_exam      ON examination_rubrics (exam_id);
CREATE INDEX IF NOT EXISTS idx_assignments_exam  ON examiner_examinations (exam_id);
