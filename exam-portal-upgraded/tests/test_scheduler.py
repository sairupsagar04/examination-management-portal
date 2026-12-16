"""Unit tests for the auto-scheduling engine (app/scheduling/engine.py).

The centrepiece is ``assert_schedule_invariants``: it re-checks every
hard constraint from scratch using only the returned result, so each
test gets full verification of room/examiner overlaps, availability,
load caps, department rule and report consistency for free.  Individual
tests then only assert what is special about their scenario.

Dates used below: 2026-12-14 is a Monday, 2026-12-15 a Tuesday.
"""

import math
import sys
from datetime import date
from pathlib import Path

import pytest

# Make the project root importable no matter where pytest is invoked
# from, so `app.scheduling.engine` always resolves.
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.scheduling.engine import (  # noqa: E402
    ExamRequest,
    ExaminerInfo,
    TimeWindow,
    generate_schedule,
)

MONDAY = "2026-12-14"
TUESDAY = "2026-12-15"


def minutes(time_text):
    """'HH:MM' -> minutes since midnight (test-local helper)."""
    hour, minute = time_text.split(":")
    return int(hour) * 60 + int(minute)


def weekday_availability(start="09:00", end="17:00"):
    """Available Monday-Friday between the given times."""
    return [(weekday, start, end) for weekday in range(5)]


def make_examiner(examiner_id, department="Mathematics", max_sessions=10,
                  availability=None):
    return ExaminerInfo(
        examiner_id=examiner_id,
        name=f"Examiner {examiner_id}",
        department=department,
        max_sessions=max_sessions,
        availability=weekday_availability() if availability is None else availability,
    )


def assert_schedule_invariants(result, exams, examiners, windows,
                               department_rule="any"):
    """Re-verify every hard constraint and the report, from the result only."""
    exams_by_id = {exam.exam_id: exam for exam in exams}
    examiners_by_id = {e.examiner_id: e for e in examiners}
    sessions = result.sessions

    # Report headline numbers and exact key set.
    assert set(result.report) == {
        "total_sessions_requested",
        "total_sessions_scheduled",
        "examiner_loads",
        "load_stddev",
        "idle_gap_minutes",
        "hard_constraint_violations",
        "department_rule",
    }
    assert result.report["total_sessions_requested"] == sum(
        exam.sessions_needed for exam in exams
    )
    assert result.report["total_sessions_scheduled"] == len(sessions)
    assert result.report["hard_constraint_violations"] == 0
    assert result.report["department_rule"] == department_rule

    # Scheduled + missing must account for every requested session.
    missing_by_exam = {}
    for entry in result.unscheduled:
        assert set(entry) == {
            "exam_id", "exam_name", "sessions_missing", "reason",
        }
        assert entry["sessions_missing"] > 0
        assert entry["reason"]  # a reason is always given
        missing_by_exam[entry["exam_id"]] = entry["sessions_missing"]
    for exam in exams:
        scheduled = sum(1 for s in sessions if s.exam_id == exam.exam_id)
        assert scheduled + missing_by_exam.get(exam.exam_id, 0) == (
            exam.sessions_needed
        )

    # Per-session checks: duration, capacity, window fit, availability,
    # department rule.
    for session in sessions:
        exam = exams_by_id[session.exam_id]
        examiner = examiners_by_id[session.examiner_id]
        start, end = minutes(session.start_time), minutes(session.end_time)
        assert end - start == exam.duration_minutes
        assert session.capacity == exam.capacity_per_session
        assert any(
            window.room == session.room
            and window.date == session.date
            and minutes(window.start_time) <= start
            and end <= minutes(window.end_time)
            for window in windows
        ), f"session {session} does not fit inside any window"
        weekday = date.fromisoformat(session.date).weekday()
        assert any(
            entry_weekday == weekday
            and minutes(avail_start) <= start
            and end <= minutes(avail_end)
            for entry_weekday, avail_start, avail_end in examiner.availability
        ), f"session {session} is outside examiner availability"
        if department_rule == "same":
            assert examiner.department == exam.department
        elif department_rule == "different":
            assert examiner.department != exam.department

    # Pairwise overlap checks: same room+date, same examiner+date.
    for i, first in enumerate(sessions):
        for second in sessions[i + 1:]:
            if first.date != second.date:
                continue
            overlaps = (
                minutes(first.start_time) < minutes(second.end_time)
                and minutes(second.start_time) < minutes(first.end_time)
            )
            if overlaps:
                assert first.room != second.room, (
                    f"room overlap: {first} vs {second}"
                )
                assert first.examiner_id != second.examiner_id, (
                    f"examiner overlap: {first} vs {second}"
                )

    # Load caps, and the report's loads must match reality (including
    # examiners with zero sessions).
    actual_loads = {e.examiner_id: 0 for e in examiners}
    for session in sessions:
        actual_loads[session.examiner_id] += 1
    assert result.report["examiner_loads"] == actual_loads
    for examiner in examiners:
        assert actual_loads[examiner.examiner_id] <= examiner.max_sessions

    # Report statistics recomputed independently.
    counted_loads = [
        actual_loads[e.examiner_id] for e in examiners if e.max_sessions > 0
    ]
    if counted_loads:
        mean = sum(counted_loads) / len(counted_loads)
        expected_stddev = math.sqrt(
            sum((load - mean) ** 2 for load in counted_loads)
            / len(counted_loads)
        )
    else:
        expected_stddev = 0.0
    assert result.report["load_stddev"] == pytest.approx(expected_stddev)

    by_examiner_day = {}
    for session in sessions:
        by_examiner_day.setdefault(
            (session.examiner_id, session.date), []
        ).append((minutes(session.start_time), minutes(session.end_time)))
    expected_idle = 0
    for bookings in by_examiner_day.values():
        bookings.sort()
        for (_, prev_end), (next_start, _) in zip(bookings, bookings[1:]):
            expected_idle += max(0, next_start - prev_end)
    assert result.report["idle_gap_minutes"] == expected_idle


# ---------------------------------------------------------------------------
# Feasible instances
# ---------------------------------------------------------------------------


def test_feasible_instance_schedules_everything():
    exams = [
        ExamRequest(1, "Calculus", "Mathematics", 2, 60, 40),
        ExamRequest(2, "Mechanics", "Physics", 2, 90, 30),
    ]
    examiners = [
        make_examiner(1, "Mathematics"),
        make_examiner(2, "Physics"),
        make_examiner(3, "Chemistry"),
    ]
    windows = [
        TimeWindow(MONDAY, "09:00", "12:00", "Room A"),
        TimeWindow(MONDAY, "09:00", "12:00", "Room B"),
        TimeWindow(TUESDAY, "09:00", "12:00", "Room A"),
    ]
    result = generate_schedule(exams, examiners, windows)
    assert len(result.sessions) == 4
    assert result.unscheduled == []
    assert_schedule_invariants(result, exams, examiners, windows)


def test_sessions_run_back_to_back_in_one_window():
    # One room, one examiner, a 2-hour window, two 1-hour sessions:
    # they must pack as 09:00-10:00 and 10:00-11:00 with no idle gap.
    exams = [ExamRequest(1, "Calculus", "Mathematics", 2, 60, 40)]
    examiners = [make_examiner(1)]
    windows = [TimeWindow(MONDAY, "09:00", "11:00", "Room A")]
    result = generate_schedule(exams, examiners, windows)
    assert [s.start_time for s in result.sessions] == ["09:00", "10:00"]
    assert result.report["idle_gap_minutes"] == 0
    assert_schedule_invariants(result, exams, examiners, windows)


def test_availability_starting_mid_window_is_respected():
    # The window opens at 09:00 but the only examiner is available from
    # 10:00, so the session must start at 10:00, not 09:00.
    exams = [ExamRequest(1, "Calculus", "Mathematics", 1, 60, 40)]
    examiners = [make_examiner(1, availability=[(0, "10:00", "12:00")])]
    windows = [TimeWindow(MONDAY, "09:00", "12:00", "Room A")]
    result = generate_schedule(exams, examiners, windows)
    assert len(result.sessions) == 1
    assert result.sessions[0].start_time == "10:00"
    assert_schedule_invariants(result, exams, examiners, windows)


# ---------------------------------------------------------------------------
# Department rules
# ---------------------------------------------------------------------------


def test_department_rule_same():
    exams = [ExamRequest(1, "Calculus", "Mathematics", 2, 60, 40)]
    examiners = [
        make_examiner(1, "Mathematics"),
        make_examiner(2, "Physics"),
        make_examiner(3, "Physics"),
    ]
    windows = [
        TimeWindow(MONDAY, "09:00", "12:00", "Room A"),
        TimeWindow(MONDAY, "09:00", "12:00", "Room B"),
    ]
    result = generate_schedule(
        exams, examiners, windows, department_rule="same"
    )
    assert len(result.sessions) == 2
    # Only the Mathematics examiner may take a Mathematics exam.
    assert {s.examiner_id for s in result.sessions} == {1}
    assert_schedule_invariants(
        result, exams, examiners, windows, department_rule="same"
    )


def test_department_rule_different():
    exams = [ExamRequest(1, "Calculus", "Mathematics", 3, 60, 40)]
    examiners = [
        make_examiner(1, "Mathematics"),
        make_examiner(2, "Physics"),
        make_examiner(3, "Chemistry"),
    ]
    windows = [
        TimeWindow(MONDAY, "09:00", "12:00", "Room A"),
        TimeWindow(MONDAY, "09:00", "12:00", "Room B"),
        TimeWindow(MONDAY, "09:00", "12:00", "Room C"),
    ]
    result = generate_schedule(
        exams, examiners, windows, department_rule="different"
    )
    assert len(result.sessions) == 3
    # The Mathematics examiner must not invigilate their own department.
    assert 1 not in {s.examiner_id for s in result.sessions}
    assert_schedule_invariants(
        result, exams, examiners, windows, department_rule="different"
    )


def test_invalid_department_rule_raises():
    with pytest.raises(ValueError):
        generate_schedule([], [], [], department_rule="opposite")


def test_non_positive_duration_or_sessions_raises():
    with pytest.raises(ValueError):
        generate_schedule(
            [ExamRequest(1, "Calculus", "Mathematics", 1, 0, 40)], [], []
        )
    with pytest.raises(ValueError):
        generate_schedule(
            [ExamRequest(1, "Calculus", "Mathematics", 0, 60, 40)], [], []
        )


# ---------------------------------------------------------------------------
# Infeasible instances: report, never raise, never violate
# ---------------------------------------------------------------------------


def test_duration_longer_than_any_window_is_unscheduled_with_reason():
    exams = [ExamRequest(1, "Calculus", "Mathematics", 2, 180, 40)]
    examiners = [make_examiner(1)]
    windows = [TimeWindow(MONDAY, "09:00", "11:00", "Room A")]  # 120 min
    result = generate_schedule(exams, examiners, windows)
    assert result.sessions == []
    assert len(result.unscheduled) == 1
    entry = result.unscheduled[0]
    assert entry["exam_id"] == 1
    assert entry["exam_name"] == "Calculus"
    assert entry["sessions_missing"] == 2
    assert "window" in entry["reason"].lower()
    assert_schedule_invariants(result, exams, examiners, windows)


def test_no_eligible_examiner_under_rule_is_unscheduled_with_reason():
    exams = [ExamRequest(1, "Calculus", "Mathematics", 1, 60, 40)]
    examiners = [make_examiner(1, "Physics"), make_examiner(2, "Chemistry")]
    windows = [TimeWindow(MONDAY, "09:00", "12:00", "Room A")]
    result = generate_schedule(
        exams, examiners, windows, department_rule="same"
    )
    assert result.sessions == []
    assert len(result.unscheduled) == 1
    assert result.unscheduled[0]["sessions_missing"] == 1
    assert "eligible" in result.unscheduled[0]["reason"].lower()
    assert_schedule_invariants(
        result, exams, examiners, windows, department_rule="same"
    )


def test_examiner_never_available_on_window_day():
    # Examiner is available Mondays only; the only window is Tuesday.
    exams = [ExamRequest(1, "Calculus", "Mathematics", 1, 60, 40)]
    examiners = [make_examiner(1, availability=[(0, "09:00", "17:00")])]
    windows = [TimeWindow(TUESDAY, "09:00", "12:00", "Room A")]
    result = generate_schedule(exams, examiners, windows)
    assert result.sessions == []
    assert result.unscheduled[0]["sessions_missing"] == 1
    assert "available" in result.unscheduled[0]["reason"].lower()
    assert_schedule_invariants(result, exams, examiners, windows)


def test_partial_schedule_when_windows_run_out():
    # Three 1-hour sessions requested, room for only two: two are
    # scheduled, one is reported missing, nothing overlaps.
    exams = [ExamRequest(1, "Calculus", "Mathematics", 3, 60, 40)]
    examiners = [make_examiner(1), make_examiner(2)]
    windows = [TimeWindow(MONDAY, "09:00", "11:00", "Room A")]
    result = generate_schedule(exams, examiners, windows)
    assert len(result.sessions) == 2
    assert result.unscheduled[0]["sessions_missing"] == 1
    assert_schedule_invariants(result, exams, examiners, windows)


# ---------------------------------------------------------------------------
# Load balancing and load caps
# ---------------------------------------------------------------------------


def test_load_balance_on_symmetric_instance():
    # 4 identical examiners, 8 identical sessions, 4 rooms: a balanced
    # schedule gives everyone exactly 2 sessions (max - min <= 1).
    exams = [ExamRequest(1, "Calculus", "Mathematics", 8, 60, 40)]
    examiners = [make_examiner(i) for i in range(1, 5)]
    windows = [
        TimeWindow(MONDAY, "09:00", "12:00", f"Room {room}")
        for room in "ABCD"
    ]
    result = generate_schedule(exams, examiners, windows)
    assert len(result.sessions) == 8
    loads = result.report["examiner_loads"].values()
    assert max(loads) - min(loads) <= 1
    assert_schedule_invariants(result, exams, examiners, windows)


def test_max_sessions_cap_respected_for_only_eligible_examiner():
    # One examiner, capped at 2 sessions, but 5 are needed and there is
    # plenty of room/time: exactly 2 scheduled, 3 reported missing.
    exams = [ExamRequest(1, "Calculus", "Mathematics", 5, 60, 40)]
    examiners = [make_examiner(1, max_sessions=2)]
    windows = [
        TimeWindow(MONDAY, "09:00", "17:00", "Room A"),
        TimeWindow(TUESDAY, "09:00", "17:00", "Room A"),
    ]
    result = generate_schedule(exams, examiners, windows)
    assert len(result.sessions) == 2
    assert result.report["examiner_loads"] == {1: 2}
    assert result.unscheduled[0]["sessions_missing"] == 3
    assert "maximum" in result.unscheduled[0]["reason"].lower()
    assert_schedule_invariants(result, exams, examiners, windows)


def test_unused_examiner_appears_in_loads_with_zero():
    exams = [ExamRequest(1, "Calculus", "Mathematics", 1, 60, 40)]
    examiners = [make_examiner(1), make_examiner(2, max_sessions=0)]
    windows = [TimeWindow(MONDAY, "09:00", "12:00", "Room A")]
    result = generate_schedule(exams, examiners, windows)
    assert result.report["examiner_loads"] == {1: 1, 2: 0}
    assert_schedule_invariants(result, exams, examiners, windows)


# ---------------------------------------------------------------------------
# Determinism
# ---------------------------------------------------------------------------


def test_deterministic_for_same_seed():
    exams = [
        ExamRequest(1, "Calculus", "Mathematics", 3, 60, 40),
        ExamRequest(2, "Mechanics", "Physics", 3, 90, 30),
        ExamRequest(3, "Organic Chemistry", "Chemistry", 2, 60, 25),
    ]
    examiners = [
        make_examiner(1, "Mathematics"),
        make_examiner(2, "Physics"),
        make_examiner(3, "Chemistry"),
        make_examiner(4, "Mathematics"),
    ]
    windows = [
        TimeWindow(MONDAY, "09:00", "13:00", "Room A"),
        TimeWindow(MONDAY, "09:00", "13:00", "Room B"),
        TimeWindow(TUESDAY, "09:00", "13:00", "Room A"),
        TimeWindow(TUESDAY, "09:00", "13:00", "Room B"),
    ]
    first = generate_schedule(exams, examiners, windows, seed=42)
    second = generate_schedule(exams, examiners, windows, seed=42)
    assert first.sessions == second.sessions
    assert first.unscheduled == second.unscheduled
    assert first.report == second.report
    assert_schedule_invariants(first, exams, examiners, windows)
