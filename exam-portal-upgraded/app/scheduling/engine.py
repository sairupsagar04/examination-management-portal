"""Auto-scheduling engine for examination sessions.

This module is pure Python (standard library only) and has no knowledge of
Flask or the database.  The web layer converts its database rows into the
small dataclasses defined below, calls :func:`generate_schedule`, and then
stores whatever sessions come back.  Keeping the engine separate like this
means it can be unit-tested on its own, which is what
``tests/test_scheduler.py`` does.

The problem
-----------
Each examination needs a number of identical sessions (for example, a
120-student exam in rooms that seat 40 needs 3 sessions).  Every session
must be placed inside one candidate time window (a date, a start/end time
and a room) and assigned to one examiner.  The hard constraints are:

* a session fits entirely inside its window;
* two sessions in the same room on the same date never overlap;
* an examiner's sessions on one date never overlap;
* a session fits inside one of the examiner's availability entries for
  that date's weekday;
* an examiner never exceeds ``max_sessions`` in total;
* the department rule (``"any"`` / ``"same"`` / ``"different"``) holds
  between the exam's department and the examiner's department.

Hard constraints are never violated in the returned sessions.  If some
sessions cannot be placed, they are reported in ``unscheduled`` with a
human-readable reason instead of raising an exception.  Exceptions
(``ValueError``) are reserved for invalid arguments: an unknown
department rule, or an exam with a non-positive duration / session count.

The algorithm (two phases)
--------------------------
Phase 1 -- greedy construction.  Every individual session is a "job".
Jobs are ordered by constrainedness: sessions of the exam with the fewest
eligible examiners are placed first (they have the least freedom, so they
get first pick), with ties broken by exam id.  For each job we look at
every feasible combination of (window, start time, examiner) and pick the
cheapest one, where cost is compared lexicographically as:

1. the examiner's current load (fewest sessions first -- this is what
   balances the load across examiners), then
2. the idle gap the placement would create in that examiner's day
   (prefer back-to-back sessions over leaving dead time), then
3. date, start time, room and examiner id, purely so the result is
   deterministic.

Candidate start times are not every minute of the day; they are the
window start, the end of a session already placed in that window/room,
the end of one of the examiner's sessions that day, and the start of one
of the examiner's availability entries.  Any sensible placement can be
slid earlier until it hits one of those moments, so this small candidate
set does not lose useful placements while keeping the search fast.

Phase 2 -- local-search improvement.  Greedy placement can occasionally
leave one examiner much busier than another (for example when
availability forced early choices).  We repeatedly look for a session
assigned to a heavily loaded examiner that could instead be given to a
much less loaded eligible examiner at the same time and in the same room,
and we make the move only when every hard constraint still holds and the
load variance strictly decreases.  Moving one session from an examiner
with load ``a`` to one with load ``b`` reduces the sum of squared loads
(and therefore the variance) exactly when ``a - b >= 2``, so that is the
condition we require.  At most 200 moves are made, so this phase always
terminates quickly.

Determinism: every tie is broken by explicit sorting (never by dict or
set iteration order), so the same inputs always produce identical
output.  The ``seed`` parameter is accepted for API compatibility and
future tie-breaking experiments; the current implementation does not
need randomness because deterministic sorting already resolves all ties.

Complexity, in plain terms: if there are J session-jobs, W windows and
E examiners, phase 1 examines roughly J x W x E combinations, each with
a handful of candidate start times and a conflict check against only the
bookings in the same room/day and for the same examiner/day (we keep
small indexes for those, see ``_PartialSchedule``).  Phase 2 does at most
200 passes, each scanning the placed sessions against the examiners.
For a college exam portal (hundreds of sessions at most) this runs in
well under a second.

Assumptions: exam ids and examiner ids are unique, dates are
``"YYYY-MM-DD"`` and times are ``"HH:MM"`` (24-hour).  Malformed dates
or times raise ``ValueError``.
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from datetime import date

__all__ = [
    "ExamRequest",
    "ExaminerInfo",
    "TimeWindow",
    "ScheduledSession",
    "ScheduleResult",
    "generate_schedule",
]

# The only department rules the caller may ask for.
_VALID_DEPARTMENT_RULES = ("any", "same", "different")

# Upper bound on local-search moves, so phase 2 always terminates fast.
_MAX_LOCAL_SEARCH_MOVES = 200


# ---------------------------------------------------------------------------
# Public data types (the interface the rest of the portal codes against)
# ---------------------------------------------------------------------------


@dataclass
class ExamRequest:
    """One examination that needs ``sessions_needed`` identical sessions."""

    exam_id: int
    exam_name: str
    department: str
    sessions_needed: int
    duration_minutes: int
    capacity_per_session: int


@dataclass
class ExaminerInfo:
    """One examiner who can be assigned sessions.

    ``availability`` is a list of ``(weekday, start, end)`` entries where
    weekday is 0=Monday .. 6=Sunday and start/end are ``"HH:MM"`` strings,
    e.g. ``[(0, "09:00", "17:00"), (2, "09:00", "13:00")]`` means
    "Mondays 9-5 and Wednesdays 9-1".  ``max_sessions`` caps the total
    number of sessions this examiner may take in the planning horizon.
    """

    examiner_id: int
    name: str
    department: str
    max_sessions: int  # max sessions in the planning horizon
    availability: list  # list of (weekday:int 0=Mon..6=Sun, start:"HH:MM", end:"HH:MM")


@dataclass
class TimeWindow:
    """A candidate slot: one room, on one date, between two times.

    A session placed in this window must start at or after
    ``start_time`` and end at or before ``end_time``.  Several sessions
    may share one window back-to-back, and the caller may supply several
    windows for the same room/date; the room-overlap rule still applies
    across all of them.
    """

    date: str  # "YYYY-MM-DD"
    start_time: str  # "HH:MM"
    end_time: str  # "HH:MM"
    room: str


@dataclass
class ScheduledSession:
    """One placed session: the output row the portal will store."""

    exam_id: int
    examiner_id: int
    date: str
    start_time: str
    end_time: str
    room: str
    capacity: int


@dataclass
class ScheduleResult:
    """Everything :func:`generate_schedule` returns.

    ``unscheduled`` holds one dict per exam that could not be fully
    placed: ``{"exam_id", "exam_name", "sessions_missing", "reason"}``.
    ``report`` holds summary statistics; see :func:`generate_schedule`.
    """

    sessions: list  # list[ScheduledSession]
    unscheduled: list  # list[dict]: {"exam_id":int, "exam_name":str, "sessions_missing":int, "reason":str}
    report: dict  # see generate_schedule docstring


# ---------------------------------------------------------------------------
# Small helpers: time/date parsing and overlap arithmetic
#
# Internally all times are converted to "minutes since midnight" integers.
# Comparing and adding integers is much simpler and less error-prone than
# doing arithmetic on "HH:MM" strings, so we parse once at the boundary
# and format back only when building the result.
# ---------------------------------------------------------------------------


def _parse_time(value: str) -> int:
    """Convert an ``"HH:MM"`` string to minutes since midnight."""
    try:
        hour_text, minute_text = value.split(":")
        hour = int(hour_text)
        minute = int(minute_text)
    except (AttributeError, ValueError) as exc:
        raise ValueError(f"Invalid time {value!r}; expected 'HH:MM'") from exc
    # "24:00" is allowed as an end-of-day boundary; anything beyond is not.
    if not (0 <= minute < 60) or not (0 <= hour <= 24) or (hour == 24 and minute != 0):
        raise ValueError(f"Invalid time {value!r}; expected 'HH:MM'")
    return hour * 60 + minute


def _format_time(minutes: int) -> str:
    """Convert minutes since midnight back to an ``"HH:MM"`` string."""
    return f"{minutes // 60:02d}:{minutes % 60:02d}"


def _weekday_of(date_text: str) -> int:
    """Weekday of a ``"YYYY-MM-DD"`` date: 0=Monday .. 6=Sunday."""
    try:
        return date.fromisoformat(date_text).weekday()
    except (TypeError, ValueError) as exc:
        raise ValueError(f"Invalid date {date_text!r}; expected 'YYYY-MM-DD'") from exc


def _overlaps(start_a: int, end_a: int, start_b: int, end_b: int) -> bool:
    """True if two half-open intervals [start, end) share any minute.

    Half-open means back-to-back sessions (one ends at 10:00, the next
    starts at 10:00) do *not* count as overlapping, which is what we want.
    """
    return start_a < end_b and start_b < end_a


def _department_ok(rule: str, exam_department: str, examiner_department: str) -> bool:
    """Check the department rule for one (exam, examiner) pairing."""
    if rule == "any":
        return True
    if rule == "same":
        return examiner_department == exam_department
    # The only remaining valid rule is "different" (validated up front).
    return examiner_department != exam_department


# ---------------------------------------------------------------------------
# Internal working structures (not part of the public interface)
# ---------------------------------------------------------------------------


@dataclass
class _WindowSlot:
    """A TimeWindow with its times/date pre-parsed, plus its input index.

    The index lets us remember which window a session was placed in, so
    candidate start times can include "right after a session already in
    this window".  It is also the final deterministic tie-breaker.
    """

    index: int
    window: TimeWindow
    start: int  # minutes since midnight
    end: int  # minutes since midnight
    weekday: int  # 0=Monday .. 6=Sunday


@dataclass
class _Placed:
    """A session placed during construction, with numeric start/end.

    ``session`` is the public object that will eventually be returned;
    keeping ``start``/``end`` as integers alongside it avoids re-parsing
    its time strings in every conflict check.
    """

    session: ScheduledSession
    window_index: int
    start: int
    end: int


class _PartialSchedule:
    """The schedule built so far, plus indexes for fast conflict checks.

    Instead of scanning every placed session for every candidate, we keep
    three small indexes of (start, end) bookings:

    * ``room_bookings[(room, date)]``      -- for room conflicts,
    * ``examiner_bookings[(examiner_id, date)]`` -- for examiner conflicts
      and idle-gap calculations,
    * ``window_bookings[window_index]``    -- for candidate start times.

    ``loads`` tracks how many sessions each examiner currently has; every
    examiner starts at 0, including examiners who end up unused.
    """

    def __init__(self, examiners: list[ExaminerInfo]) -> None:
        self.placed: list[_Placed] = []
        self.loads: dict[int, int] = {e.examiner_id: 0 for e in examiners}
        self.room_bookings: dict[tuple[str, str], list[tuple[int, int]]] = {}
        self.examiner_bookings: dict[tuple[int, str], list[tuple[int, int]]] = {}
        self.window_bookings: dict[int, list[tuple[int, int]]] = {}

    def add(self, item: _Placed) -> None:
        """Record a newly placed session in every index."""
        session = item.session
        self.placed.append(item)
        self.loads[session.examiner_id] += 1
        self.room_bookings.setdefault((session.room, session.date), []).append(
            (item.start, item.end)
        )
        self.examiner_bookings.setdefault(
            (session.examiner_id, session.date), []
        ).append((item.start, item.end))
        self.window_bookings.setdefault(item.window_index, []).append(
            (item.start, item.end)
        )

    def reassign(self, item: _Placed, new_examiner_id: int) -> None:
        """Move a placed session to a different examiner (same time/room).

        Used by the local-search phase.  Room and window bookings do not
        change; only the examiner index and the two loads do.
        """
        old_examiner_id = item.session.examiner_id
        old_key = (old_examiner_id, item.session.date)
        # The (start, end) pair is unique for this examiner/day because
        # their sessions never overlap, so list.remove finds the right one.
        self.examiner_bookings[old_key].remove((item.start, item.end))
        self.examiner_bookings.setdefault(
            (new_examiner_id, item.session.date), []
        ).append((item.start, item.end))
        self.loads[old_examiner_id] -= 1
        self.loads[new_examiner_id] += 1
        item.session.examiner_id = new_examiner_id

    def room_conflict(self, room: str, date_text: str, start: int, end: int) -> bool:
        """True if the room is already booked at an overlapping time."""
        for booked_start, booked_end in self.room_bookings.get((room, date_text), []):
            if _overlaps(start, end, booked_start, booked_end):
                return True
        return False

    def examiner_conflict(
        self, examiner_id: int, date_text: str, start: int, end: int
    ) -> bool:
        """True if the examiner already has a session overlapping this one."""
        for booked_start, booked_end in self.examiner_bookings.get(
            (examiner_id, date_text), []
        ):
            if _overlaps(start, end, booked_start, booked_end):
                return True
        return False

    def idle_gap_delta(
        self, examiner_id: int, date_text: str, start: int, end: int
    ) -> int:
        """Change in the examiner's idle time that day if we add this session.

        Idle time is the dead time between consecutive sessions.  Adding a
        session can create new gaps (placing it far from the examiner's
        other sessions that day) or fill an existing gap (placing it
        between two sessions), in which case the delta is negative.  The
        greedy cost prefers smaller deltas, i.e. compact days.
        """
        bookings = sorted(self.examiner_bookings.get((examiner_id, date_text), []))
        if not bookings:
            return 0  # First session of the day creates no gap.
        previous_end = None  # End of the latest session before this one.
        next_start = None  # Start of the earliest session after this one.
        for booked_start, booked_end in bookings:
            if booked_end <= start:
                previous_end = booked_end
            elif booked_start >= end and next_start is None:
                next_start = booked_start
        delta = 0
        if previous_end is not None:
            delta += start - previous_end  # Gap before the new session.
        if next_start is not None:
            delta += next_start - end  # Gap after the new session.
        if previous_end is not None and next_start is not None:
            # The old gap between those two sessions disappears, replaced
            # by the two smaller gaps counted above.
            delta -= next_start - previous_end
        return delta

    def candidate_starts(
        self,
        slot: _WindowSlot,
        examiner: ExaminerInfo,
        availability: list[tuple[int, int, int]],
        duration: int,
    ) -> list[int]:
        """Sensible start times for a session in this window with this examiner.

        The candidates are: the window start; the end of each session
        already in this window; the end of each session already in this
        room that day (covers overlapping windows for the same room); the
        end of each of the examiner's sessions that day (back-to-back for
        the examiner); and the start of each of the examiner's
        availability entries for that weekday (covers an examiner who
        only becomes available part-way through the window).  Starts that
        would run past the window end are filtered out.
        """
        starts = {slot.start}
        for _, booked_end in self.window_bookings.get(slot.index, []):
            starts.add(booked_end)
        for _, booked_end in self.room_bookings.get(
            (slot.window.room, slot.window.date), []
        ):
            starts.add(booked_end)
        for _, booked_end in self.examiner_bookings.get(
            (examiner.examiner_id, slot.window.date), []
        ):
            starts.add(booked_end)
        for weekday, avail_start, _avail_end in availability:
            if weekday == slot.weekday:
                starts.add(avail_start)
        # Keep only starts inside the window with room for the session,
        # and sort so iteration order is deterministic.
        return sorted(
            start
            for start in starts
            if slot.start <= start and start + duration <= slot.end
        )


# ---------------------------------------------------------------------------
# Feasibility checks shared by both phases
# ---------------------------------------------------------------------------


def _is_available(
    availability: list[tuple[int, int, int]], weekday: int, start: int, end: int
) -> bool:
    """True if [start, end) fits inside one availability entry that weekday.

    ``availability`` entries are pre-parsed (weekday, start, end) triples
    with times in minutes since midnight.
    """
    for entry_weekday, avail_start, avail_end in availability:
        if entry_weekday == weekday and avail_start <= start and end <= avail_end:
            return True
    return False


def _can_place(
    schedule: _PartialSchedule,
    exam: ExamRequest,
    examiner: ExaminerInfo,
    slot: _WindowSlot,
    start: int,
    availability: list[tuple[int, int, int]],
    department_rule: str,
) -> bool:
    """Check every hard constraint for one candidate placement.

    This is the single gatekeeper for phase 1: a session is only ever
    added after this returns True, which is why the result can never
    contain a hard-constraint violation.
    """
    end = start + exam.duration_minutes
    if start < slot.start or end > slot.end:
        return False  # Must fit entirely inside the window.
    if not _department_ok(department_rule, exam.department, examiner.department):
        return False
    if schedule.loads[examiner.examiner_id] >= examiner.max_sessions:
        return False  # Examiner is already at their load cap.
    if not _is_available(availability, slot.weekday, start, end):
        return False
    if schedule.room_conflict(slot.window.room, slot.window.date, start, end):
        return False
    if schedule.examiner_conflict(
        examiner.examiner_id, slot.window.date, start, end
    ):
        return False
    return True


def _eligible_examiners(
    exam: ExamRequest, examiners: list[ExaminerInfo], department_rule: str
) -> list[ExaminerInfo]:
    """Examiners who could ever take this exam, sorted by examiner id.

    "Could ever" means the department rule allows them and their load cap
    is at least 1.  Availability and current load are checked per
    placement, because they depend on the specific time chosen.  Sorting
    by id keeps iteration deterministic regardless of input order.
    """
    eligible = [
        examiner
        for examiner in examiners
        if examiner.max_sessions > 0
        and _department_ok(department_rule, exam.department, examiner.department)
    ]
    return sorted(eligible, key=lambda examiner: examiner.examiner_id)


# ---------------------------------------------------------------------------
# Phase 1: greedy construction
# ---------------------------------------------------------------------------


def _greedy_place_all(
    exams: list[ExamRequest],
    examiners: list[ExaminerInfo],
    slots: list[_WindowSlot],
    availability_by_examiner: dict[int, list[tuple[int, int, int]]],
    department_rule: str,
) -> _PartialSchedule:
    """Place as many sessions as possible, most-constrained exam first."""
    schedule = _PartialSchedule(examiners)

    # Work out eligibility once per exam; the count also drives job order.
    eligible_by_exam: dict[int, list[ExaminerInfo]] = {
        exam.exam_id: _eligible_examiners(exam, examiners, department_rule)
        for exam in exams
    }

    # Expand each exam into individual session-jobs, then order them by
    # constrainedness: fewest eligible examiners first, then exam id,
    # then the session's own index (so the order is fully deterministic).
    jobs = [
        (exam, session_index)
        for exam in exams
        for session_index in range(exam.sessions_needed)
    ]
    jobs.sort(
        key=lambda job: (
            len(eligible_by_exam[job[0].exam_id]),
            job[0].exam_id,
            job[1],
        )
    )

    for exam, _session_index in jobs:
        best = None  # (cost tuple, slot, start, examiner) of best placement
        for slot in slots:
            if slot.end - slot.start < exam.duration_minutes:
                continue  # This window can never hold this exam's session.
            for examiner in eligible_by_exam[exam.exam_id]:
                if schedule.loads[examiner.examiner_id] >= examiner.max_sessions:
                    continue  # At cap; no point checking times for them.
                availability = availability_by_examiner[examiner.examiner_id]
                for start in schedule.candidate_starts(
                    slot, examiner, availability, exam.duration_minutes
                ):
                    if not _can_place(
                        schedule,
                        exam,
                        examiner,
                        slot,
                        start,
                        availability,
                        department_rule,
                    ):
                        continue
                    end = start + exam.duration_minutes
                    # Lexicographic cost: examiner load first (balance),
                    # then idle gap created, then date/time/room/ids so
                    # that ties always resolve the same way.
                    cost = (
                        schedule.loads[examiner.examiner_id],
                        schedule.idle_gap_delta(
                            examiner.examiner_id, slot.window.date, start, end
                        ),
                        slot.window.date,
                        start,
                        slot.window.room,
                        examiner.examiner_id,
                        slot.index,
                    )
                    if best is None or cost < best[0]:
                        best = (cost, slot, start, examiner)
        if best is None:
            # No feasible placement right now.  Leave the session
            # unplaced; it will be reported in "unscheduled" with a
            # reason.  Later jobs may still be placeable, so we continue
            # rather than stopping.
            continue
        _cost, slot, start, examiner = best
        end = start + exam.duration_minutes
        schedule.add(
            _Placed(
                session=ScheduledSession(
                    exam_id=exam.exam_id,
                    examiner_id=examiner.examiner_id,
                    date=slot.window.date,
                    start_time=_format_time(start),
                    end_time=_format_time(end),
                    room=slot.window.room,
                    capacity=exam.capacity_per_session,
                ),
                window_index=slot.index,
                start=start,
                end=end,
            )
        )
    return schedule


# ---------------------------------------------------------------------------
# Phase 2: local-search improvement by examiner reassignment
# ---------------------------------------------------------------------------


def _find_improving_move(
    schedule: _PartialSchedule,
    exams_by_id: dict[int, ExamRequest],
    examiners: list[ExaminerInfo],
    availability_by_examiner: dict[int, list[tuple[int, int, int]]],
    department_rule: str,
) -> tuple[_Placed, ExaminerInfo] | None:
    """Find one reassignment that strictly reduces load variance, or None.

    We consider source examiners from most loaded to least, their
    sessions in date/time order, and target examiners from least loaded
    to most, returning the first legal move.  Fixed iteration orders
    keep the whole phase deterministic.
    """
    sources = sorted(
        examiners,
        key=lambda e: (-schedule.loads[e.examiner_id], e.examiner_id),
    )
    targets = sorted(
        examiners,
        key=lambda e: (schedule.loads[e.examiner_id], e.examiner_id),
    )
    # Sessions in a stable order, so "first move found" is well defined.
    ordered_placed = sorted(
        schedule.placed,
        key=lambda item: (
            item.session.date,
            item.start,
            item.session.room,
            item.session.exam_id,
            item.session.examiner_id,
        ),
    )
    for source in sources:
        source_load = schedule.loads[source.examiner_id]
        if source_load < 2:
            continue  # Need a load difference of at least 2 to improve.
        for item in ordered_placed:
            if item.session.examiner_id != source.examiner_id:
                continue
            exam = exams_by_id[item.session.exam_id]
            weekday = _weekday_of(item.session.date)
            for target in targets:
                # Moving a session from load a to load b reduces the sum
                # of squared loads iff a - b >= 2 (see module docstring).
                # Anything else would not strictly reduce variance.
                if schedule.loads[target.examiner_id] > source_load - 2:
                    continue
                if schedule.loads[target.examiner_id] >= target.max_sessions:
                    continue  # Target is at their cap.
                if not _department_ok(
                    department_rule, exam.department, target.department
                ):
                    continue
                if not _is_available(
                    availability_by_examiner[target.examiner_id],
                    weekday,
                    item.start,
                    item.end,
                ):
                    continue
                if schedule.examiner_conflict(
                    target.examiner_id, item.session.date, item.start, item.end
                ):
                    continue
                # Same time and room, so room/window constraints are
                # unaffected; every other hard constraint was checked
                # above.  This move is safe and improves balance.
                return item, target
    return None


def _local_search_improve(
    schedule: _PartialSchedule,
    exams_by_id: dict[int, ExamRequest],
    examiners: list[ExaminerInfo],
    availability_by_examiner: dict[int, list[tuple[int, int, int]]],
    department_rule: str,
) -> None:
    """Repeatedly apply improving reassignments, up to a bounded count."""
    for _ in range(_MAX_LOCAL_SEARCH_MOVES):
        move = _find_improving_move(
            schedule,
            exams_by_id,
            examiners,
            availability_by_examiner,
            department_rule,
        )
        if move is None:
            return  # No improving move exists; we are done.
        item, target = move
        schedule.reassign(item, target.examiner_id)


# ---------------------------------------------------------------------------
# Reporting: unscheduled reasons, statistics, and self-verification
# ---------------------------------------------------------------------------


def _ever_feasible(
    exam: ExamRequest,
    eligible: list[ExaminerInfo],
    slots: list[_WindowSlot],
    availability_by_examiner: dict[int, list[tuple[int, int, int]]],
) -> bool:
    """Could this exam's session fit anywhere, ignoring other sessions?

    Used only to explain *why* sessions are missing: it distinguishes
    "the inputs can never work" (availability never overlaps a suitable
    window) from "the inputs could work but everything filled up".
    """
    for slot in slots:
        if slot.end - slot.start < exam.duration_minutes:
            continue
        for examiner in eligible:
            for weekday, avail_start, avail_end in availability_by_examiner[
                examiner.examiner_id
            ]:
                if weekday != slot.weekday:
                    continue
                # The session must lie in the overlap of window and
                # availability; check whether that overlap is long enough.
                overlap_start = max(slot.start, avail_start)
                overlap_end = min(slot.end, avail_end)
                if overlap_end - overlap_start >= exam.duration_minutes:
                    return True
    return False


def _unscheduled_reason(
    exam: ExamRequest,
    eligible: list[ExaminerInfo],
    slots: list[_WindowSlot],
    schedule: _PartialSchedule,
    availability_by_examiner: dict[int, list[tuple[int, int, int]]],
    department_rule: str,
) -> str:
    """An honest, human-readable reason this exam has missing sessions.

    The checks run from most fundamental to most incidental, so the
    admin is told the real blocker (e.g. "no eligible examiner") rather
    than a generic "could not schedule".
    """
    if not eligible:
        return (
            f"No eligible examiner for department '{exam.department}' "
            f"under the '{department_rule}' department rule "
            f"(or all matching examiners have max_sessions = 0)."
        )
    if not any(
        slot.end - slot.start >= exam.duration_minutes for slot in slots
    ):
        return (
            f"No time window is long enough for a "
            f"{exam.duration_minutes}-minute session."
        )
    if not _ever_feasible(exam, eligible, slots, availability_by_examiner):
        return (
            "No eligible examiner is available at a time that overlaps "
            "a suitable window."
        )
    if all(
        schedule.loads[examiner.examiner_id] >= examiner.max_sessions
        for examiner in eligible
    ):
        return "All eligible examiners have reached their maximum number of sessions."
    return "All suitable windows are full or conflict with already scheduled sessions."


def _count_violations(
    sessions: list[ScheduledSession],
    exams_by_id: dict[int, ExamRequest],
    examiners_by_id: dict[int, ExaminerInfo],
    windows: list[TimeWindow],
    availability_by_examiner: dict[int, list[tuple[int, int, int]]],
    department_rule: str,
    loads: dict[int, int],
) -> int:
    """Re-check every hard constraint from scratch and count violations.

    By construction this is always 0 -- phase 1 only adds sessions that
    pass ``_can_place`` and phase 2 only makes checked moves.  We still
    verify independently so the report's claim is earned, not assumed,
    and so a future change that breaks an invariant shows up here.
    """
    violations = 0
    parsed = []  # (session, start, end) with times as minutes
    for session in sessions:
        start = _parse_time(session.start_time)
        end = _parse_time(session.end_time)
        parsed.append((session, start, end))
        exam = exams_by_id.get(session.exam_id)
        examiner = examiners_by_id.get(session.examiner_id)
        if exam is None or examiner is None or end <= start:
            violations += 1
            continue
        if not _department_ok(department_rule, exam.department, examiner.department):
            violations += 1
        if not _is_available(
            availability_by_examiner[examiner.examiner_id],
            _weekday_of(session.date),
            start,
            end,
        ):
            violations += 1
        # The session must fit inside at least one supplied window for
        # the same room and date.
        fits_a_window = any(
            window.room == session.room
            and window.date == session.date
            and _parse_time(window.start_time) <= start
            and end <= _parse_time(window.end_time)
            for window in windows
        )
        if not fits_a_window:
            violations += 1
    # Pairwise overlap checks: same room+date, and same examiner+date.
    for i in range(len(parsed)):
        session_a, start_a, end_a = parsed[i]
        for j in range(i + 1, len(parsed)):
            session_b, start_b, end_b = parsed[j]
            if session_a.date != session_b.date:
                continue
            if not _overlaps(start_a, end_a, start_b, end_b):
                continue
            if session_a.room == session_b.room:
                violations += 1
            if session_a.examiner_id == session_b.examiner_id:
                violations += 1
    # Load caps.
    for examiner in examiners_by_id.values():
        excess = loads[examiner.examiner_id] - examiner.max_sessions
        if excess > 0:
            violations += excess
    return violations


def _idle_gap_minutes(sessions: list[ScheduledSession]) -> int:
    """Total dead time between consecutive sessions of an examiner per day."""
    by_examiner_day: dict[tuple[int, str], list[tuple[int, int]]] = {}
    for session in sessions:
        key = (session.examiner_id, session.date)
        by_examiner_day.setdefault(key, []).append(
            (_parse_time(session.start_time), _parse_time(session.end_time))
        )
    total = 0
    for bookings in by_examiner_day.values():
        bookings.sort()
        for (_prev_start, prev_end), (next_start, _next_end) in zip(
            bookings, bookings[1:]
        ):
            if next_start > prev_end:
                total += next_start - prev_end
    return total


def _load_stddev(examiners: list[ExaminerInfo], loads: dict[int, int]) -> float:
    """Population standard deviation of examiner loads.

    Only examiners who may take sessions at all (``max_sessions > 0``)
    count; including a permanently-unavailable examiner at load 0 would
    make the balance look worse than it is.  Returns 0.0 when there are
    no such examiners.
    """
    values = [
        loads[examiner.examiner_id]
        for examiner in examiners
        if examiner.max_sessions > 0
    ]
    if not values:
        return 0.0
    mean = sum(values) / len(values)
    variance = sum((value - mean) ** 2 for value in values) / len(values)
    return math.sqrt(variance)


# ---------------------------------------------------------------------------
# Public entry point
# ---------------------------------------------------------------------------


def generate_schedule(
    exams,
    examiners,
    windows,
    *,
    department_rule: str = "any",
    seed: int = 42,
) -> ScheduleResult:
    """Generate a conflict-free schedule for the given exams.

    Parameters
    ----------
    exams:
        Iterable of :class:`ExamRequest`.  Each needs
        ``sessions_needed`` sessions of ``duration_minutes`` minutes,
        each with capacity ``capacity_per_session``.
    examiners:
        Iterable of :class:`ExaminerInfo` with department, load cap and
        weekly availability.
    windows:
        Iterable of :class:`TimeWindow` candidate slots (date, start,
        end, room).  A session must fit entirely inside one window.
    department_rule:
        ``"any"`` (no restriction), ``"same"`` (examiner's department
        must equal the exam's) or ``"different"`` (must not equal).
    seed:
        Accepted for determinism/API compatibility.  The current
        algorithm breaks every tie by deterministic sorting, so the same
        inputs always give identical output for any seed.

    Returns a :class:`ScheduleResult` whose ``report`` dict has keys
    ``total_sessions_requested``, ``total_sessions_scheduled``,
    ``examiner_loads`` (every examiner, even at 0), ``load_stddev``,
    ``idle_gap_minutes``, ``hard_constraint_violations`` (always 0) and
    ``department_rule``.

    Raises ``ValueError`` only for invalid arguments (unknown
    department rule, non-positive duration/session count, malformed
    date/time).  Infeasible inputs never raise; the sessions that could
    not be placed appear in ``unscheduled`` with a reason.
    """
    if department_rule not in _VALID_DEPARTMENT_RULES:
        raise ValueError(
            f"Invalid department_rule {department_rule!r}; "
            f"expected one of {_VALID_DEPARTMENT_RULES}"
        )
    # Materialise iterables once so we can pass over them several times.
    exams = list(exams)
    examiners = list(examiners)
    windows = list(windows)
    for exam in exams:
        if exam.duration_minutes <= 0:
            raise ValueError(
                f"Exam {exam.exam_id} ({exam.exam_name!r}) has "
                f"non-positive duration_minutes={exam.duration_minutes}"
            )
        if exam.sessions_needed <= 0:
            raise ValueError(
                f"Exam {exam.exam_id} ({exam.exam_name!r}) has "
                f"non-positive sessions_needed={exam.sessions_needed}"
            )

    # Pre-parse windows and availability once, so the inner loops only
    # ever compare integers.
    slots = [
        _WindowSlot(
            index=index,
            window=window,
            start=_parse_time(window.start_time),
            end=_parse_time(window.end_time),
            weekday=_weekday_of(window.date),
        )
        for index, window in enumerate(windows)
    ]
    availability_by_examiner: dict[int, list[tuple[int, int, int]]] = {
        examiner.examiner_id: [
            (weekday, _parse_time(start), _parse_time(end))
            for weekday, start, end in examiner.availability
        ]
        for examiner in examiners
    }
    exams_by_id = {exam.exam_id: exam for exam in exams}
    examiners_by_id = {examiner.examiner_id: examiner for examiner in examiners}

    # Phase 1: greedy construction.  Phase 2: local-search improvement.
    schedule = _greedy_place_all(
        exams, examiners, slots, availability_by_examiner, department_rule
    )
    _local_search_improve(
        schedule, exams_by_id, examiners, availability_by_examiner, department_rule
    )

    # Present sessions in a stable, human-friendly order: by date, then
    # start time, then room, then ids.
    sessions = sorted(
        (item.session for item in schedule.placed),
        key=lambda s: (s.date, s.start_time, s.room, s.exam_id, s.examiner_id),
    )

    # Work out which exams are short of sessions, and why.
    scheduled_per_exam: dict[int, int] = {exam.exam_id: 0 for exam in exams}
    for session in sessions:
        scheduled_per_exam[session.exam_id] += 1
    unscheduled = []
    for exam in sorted(exams, key=lambda e: e.exam_id):
        missing = exam.sessions_needed - scheduled_per_exam[exam.exam_id]
        if missing > 0:
            unscheduled.append(
                {
                    "exam_id": exam.exam_id,
                    "exam_name": exam.exam_name,
                    "sessions_missing": missing,
                    "reason": _unscheduled_reason(
                        exam,
                        _eligible_examiners(exam, examiners, department_rule),
                        slots,
                        schedule,
                        availability_by_examiner,
                        department_rule,
                    ),
                }
            )

    report = {
        "total_sessions_requested": sum(
            exam.sessions_needed for exam in exams
        ),
        "total_sessions_scheduled": len(sessions),
        # Every examiner appears, even those assigned nothing.
        "examiner_loads": {
            examiner.examiner_id: schedule.loads[examiner.examiner_id]
            for examiner in examiners
        },
        "load_stddev": _load_stddev(examiners, schedule.loads),
        "idle_gap_minutes": _idle_gap_minutes(sessions),
        "hard_constraint_violations": _count_violations(
            sessions,
            exams_by_id,
            examiners_by_id,
            windows,
            availability_by_examiner,
            department_rule,
            schedule.loads,
        ),
        "department_rule": department_rule,
    }
    return ScheduleResult(sessions=sessions, unscheduled=unscheduled, report=report)
