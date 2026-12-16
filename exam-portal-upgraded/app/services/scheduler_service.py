"""Bridge between the database and the pure-Python scheduling engine.

Flow: admin submits parameters -> engine generates a proposal -> proposal is
stored and previewed (nothing is booked yet) -> admin accepts (slots are
created in one transaction, conflicts re-checked because the world may have
changed since the preview) or discards.
"""
from datetime import date, timedelta

from ..errors import ConflictError, DomainError, NotFoundError
from ..repositories import catalog as catalog_repo
from ..repositories import slots as slots_repo
from ..repositories import users as users_repo
from ..scheduling.engine import (
    ExaminerInfo,
    ExamRequest,
    TimeWindow,
    generate_schedule,
)
from . import audit_service, notification_service, validation

# Examiners with no recorded availability are assumed available weekday
# office hours; the assumption is stated in the UI and README.
DEFAULT_AVAILABILITY = [(weekday, "09:00", "17:00") for weekday in range(5)]


class SchedulerService:
    def __init__(self, db):
        self.db = db

    def generate_proposal(self, actor, *, start_date, num_days, day_start, day_end,
                          rooms, department_rule, sessions_per_exam,
                          duration_minutes, capacity_per_session):
        start_date = validation.validate_date(start_date, "Start date")
        validation.require_future_date(start_date, "Start date")
        num_days = validation.validate_positive_int(num_days, "Number of days", maximum=31)
        day_start = validation.validate_time(day_start, "Day start")
        day_end = validation.validate_time(day_end, "Day end")
        validation.validate_time_window(day_start, day_end)
        rooms = [r.strip() for r in (rooms or "").split(",") if r.strip()]
        if not rooms:
            raise DomainError("Please provide at least one room (comma-separated).")
        department_rule = validation.validate_choice(
            department_rule, ("any", "same", "different"), "Department rule")
        sessions_per_exam = validation.validate_positive_int(
            sessions_per_exam, "Sessions per examination", maximum=20)
        duration_minutes = validation.validate_positive_int(
            duration_minutes, "Session duration", maximum=480)
        capacity_per_session = validation.validate_positive_int(
            capacity_per_session, "Capacity per session", maximum=1000)

        with self.db.read() as con:
            examinations = catalog_repo.list_examinations(con, active_only=True)
            examiners = users_repo.list_examiners(con, active_only=True)
            availability = {
                e["examiner_id"]: [
                    (a["weekday"], a["start_time"], a["end_time"])
                    for a in users_repo.list_examiner_availability(con, e["examiner_id"])
                ]
                for e in examiners
            }
        if not examinations:
            raise DomainError("There are no active examinations to schedule.")
        if not examiners:
            raise DomainError("There are no active examiners to schedule with.")

        exam_requests = [
            ExamRequest(
                exam_id=e["exam_id"], exam_name=e["exam_name"],
                department=e["department"], sessions_needed=sessions_per_exam,
                duration_minutes=duration_minutes,
                capacity_per_session=capacity_per_session)
            for e in examinations
        ]
        examiner_infos = [
            ExaminerInfo(
                examiner_id=e["examiner_id"], name=e["name"],
                department=e["department"], max_sessions=e["max_weekly_load"],
                availability=availability[e["examiner_id"]] or DEFAULT_AVAILABILITY)
            for e in examiners
        ]
        first_day = date.fromisoformat(start_date)
        windows = [
            TimeWindow(date=(first_day + timedelta(days=offset)).isoformat(),
                       start_time=day_start, end_time=day_end, room=room)
            for offset in range(num_days)
            for room in rooms
        ]

        result = generate_schedule(
            exam_requests, examiner_infos, windows,
            department_rule=department_rule, seed=42)

        exam_by_id = {e["exam_id"]: e for e in examinations}
        examiner_by_id = {e["examiner_id"]: e for e in examiners}
        payload = {
            "params": {
                "start_date": start_date, "num_days": num_days,
                "day_start": day_start, "day_end": day_end, "rooms": rooms,
                "department_rule": department_rule,
                "sessions_per_exam": sessions_per_exam,
                "duration_minutes": duration_minutes,
                "capacity_per_session": capacity_per_session,
            },
            "sessions": [
                {
                    "exam_id": s.exam_id,
                    "exam_name": exam_by_id[s.exam_id]["exam_name"],
                    "course_code": exam_by_id[s.exam_id]["course_code"],
                    "examiner_id": s.examiner_id,
                    "examiner_name": examiner_by_id[s.examiner_id]["name"],
                    "date": s.date, "start_time": s.start_time,
                    "end_time": s.end_time, "room": s.room,
                    "capacity": s.capacity,
                }
                for s in sorted(result.sessions,
                                key=lambda s: (s.date, s.start_time, s.room))
            ],
            "unscheduled": result.unscheduled,
            "report": result.report,
            "examiner_loads": [
                {"examiner_name": examiner_by_id[eid]["name"], "sessions": load}
                for eid, load in sorted(result.report["examiner_loads"].items(),
                                        key=lambda kv: examiner_by_id[kv[0]]["name"])
            ],
        }

        with self.db.write() as con:
            proposal_id = catalog_repo.create_proposal(con, actor["user_id"], payload)
            audit_service.record(
                con, actor, "schedule.proposed", "schedule_proposal", proposal_id,
                f"Auto-schedule proposed: {result.report['total_sessions_scheduled']}/"
                f"{result.report['total_sessions_requested']} sessions placed "
                f"(department rule: {department_rule}).")
        return proposal_id

    def get_proposal(self, proposal_id):
        with self.db.read() as con:
            proposal = catalog_repo.get_proposal(con, proposal_id)
        if proposal is None:
            raise NotFoundError("Schedule proposal not found.")
        return proposal

    def accept_proposal(self, actor, proposal_id):
        """Persist a previewed proposal as real slots, all-or-nothing."""
        with self.db.write() as con:
            proposal = catalog_repo.get_proposal(con, proposal_id)
            if proposal is None:
                raise NotFoundError("Schedule proposal not found.")
            if proposal["status"] != "Proposed":
                raise ConflictError(
                    f"This proposal was already {proposal['status'].lower()}.")
            sessions = proposal["payload"]["sessions"]
            if not sessions:
                raise DomainError("This proposal contains no sessions to accept.")

            # Re-check conflicts against current state: slots may have been
            # created manually since the preview was generated.
            for s in sessions:
                if slots_repo.examiner_has_overlap(
                        con, s["examiner_id"], s["date"], s["start_time"], s["end_time"]):
                    raise ConflictError(
                        f"{s['examiner_name']} now has a conflicting slot on "
                        f"{s['date']} {s['start_time']}. Regenerate the schedule.")
                if slots_repo.room_has_overlap(
                        con, s["room"], s["date"], s["start_time"], s["end_time"]):
                    raise ConflictError(
                        f"Room {s['room']} now has a conflicting slot on "
                        f"{s['date']} {s['start_time']}. Regenerate the schedule.")

            notified = set()
            for s in sessions:
                # Ensure the examiner is assigned to the exam so they can
                # manage the slot afterwards (INSERT OR IGNORE semantics).
                con.execute(
                    """INSERT OR IGNORE INTO examiner_examinations (examiner_id, exam_id)
                       VALUES (?, ?)""",
                    (s["examiner_id"], s["exam_id"]))
                slots_repo.create_slot(
                    con, s["exam_id"], s["examiner_id"], s["room"], s["date"],
                    s["start_time"], s["end_time"], s["capacity"])
                if s["examiner_id"] not in notified:
                    examiner = users_repo.get_examiner(con, s["examiner_id"])
                    if examiner:
                        notification_service.notify(
                            con, examiner["user_id"],
                            "New examination slots scheduled for you",
                            "The auto-scheduler created slots assigned to you. "
                            "See My Slots for dates and rooms.",
                            email=examiner["email"])
                    notified.add(s["examiner_id"])

            catalog_repo.set_proposal_status(con, proposal_id, "Accepted")
            audit_service.record(
                con, actor, "schedule.accepted", "schedule_proposal", proposal_id,
                f"Auto-schedule accepted: {len(sessions)} slot(s) created.")
        return len(sessions)

    def discard_proposal(self, actor, proposal_id):
        with self.db.write() as con:
            proposal = catalog_repo.get_proposal(con, proposal_id)
            if proposal is None:
                raise NotFoundError("Schedule proposal not found.")
            if proposal["status"] != "Proposed":
                raise ConflictError(
                    f"This proposal was already {proposal['status'].lower()}.")
            catalog_repo.set_proposal_status(con, proposal_id, "Discarded")
            audit_service.record(
                con, actor, "schedule.discarded", "schedule_proposal", proposal_id,
                "Auto-schedule proposal discarded without creating slots.")
