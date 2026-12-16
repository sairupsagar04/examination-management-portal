"""Seed realistic demo data so every dashboard looks alive on first run.

Usage:
    flask --app run seed-demo          (or: python -m scripts.seed_demo)

Dates are generated relative to *today*, so upcoming slots are always in the
future and evaluated results always in the past, whenever the demo is run.
Re-running is safe: if the admin account already exists, seeding is skipped.

Demo accounts (also in README — change/remove before any real deployment):
    admin        / Admin@123      (Admin)
    prof.mehta   / Examiner@123   (Examiner, CSE)  + prof.rao, prof.iyer,
                                  prof.khan, prof.das
    aarav        / Student@123    (Student, CSE)   + diya, kabir, meera,
                                  rohan, sara, vikram, ananya
    new.student  / Student@123    (Pending — approve from Admin > Approvals)
"""
from datetime import date, timedelta

from werkzeug.security import generate_password_hash

from app.db import Database
from app.repositories import audit as audit_repo
from app.repositories import bookings as bookings_repo
from app.repositories import catalog as catalog_repo
from app.repositories import evaluations as evaluations_repo
from app.repositories import slots as slots_repo
from app.repositories import users as users_repo
from app.services.evaluation_service import compute_weighted_percentage

ADMIN_ACTOR = {"user_id": None, "display_name": "Seed Script", "role": "System"}


def _d(offset_days: int) -> str:
    return (date.today() + timedelta(days=offset_days)).isoformat()


def seed(db: Database) -> str:
    db.init_schema()
    with db.read() as con:
        if users_repo.get_user_by_username_or_email(con, "admin") is not None:
            return "Demo data already present; skipping seed."

    with db.write() as con:
        # ------------------------------------------------------------ users --
        admin_id = users_repo.create_user(
            con, "admin", generate_password_hash("Admin@123"), "Admin", status="Active")

        examiners = {}
        examiner_specs = [
            # username, name, department, max weekly load
            ("prof.mehta", "Prof. Anjali Mehta", "CSE", 8),
            ("prof.rao", "Prof. Srinivas Rao", "CSE", 6),
            ("prof.iyer", "Prof. Lakshmi Iyer", "ECE", 8),
            ("prof.khan", "Prof. Imran Khan", "IT", 6),
            ("prof.das", "Prof. Debasish Das", "MECH", 5),
        ]
        for username, name, dept, load in examiner_specs:
            uid = users_repo.create_user(
                con, username, generate_password_hash("Examiner@123"),
                "Examiner", status="Active")
            examiners[username] = users_repo.create_examiner_profile(
                con, uid, name, f"{username}@example.edu", dept, max_weekly_load=load)
            # Weekday availability (Mon-Fri), slightly varied per examiner.
            for weekday in range(5):
                start = "09:00" if weekday % 2 == 0 else "10:00"
                users_repo.add_examiner_availability(
                    con, examiners[username], weekday, start, "17:00")

        students = {}
        student_specs = [
            ("aarav", "Aarav Sharma", "CSE"), ("diya", "Diya Patel", "CSE"),
            ("kabir", "Kabir Singh", "IT"), ("meera", "Meera Nair", "CSE"),
            ("rohan", "Rohan Verma", "ECE"), ("sara", "Sara Thomas", "IT"),
            ("vikram", "Vikram Reddy", "CSE"), ("ananya", "Ananya Gupta", "ECE"),
        ]
        for username, name, dept in student_specs:
            uid = users_repo.create_user(
                con, username, generate_password_hash("Student@123"),
                "Student", status="Active")
            students[username] = users_repo.create_student_profile(
                con, uid, name, f"{username}@example.edu", dept)

        # One pending student + one pending examiner for the approvals demo.
        uid = users_repo.create_user(
            con, "new.student", generate_password_hash("Student@123"),
            "Student", status="Pending")
        users_repo.create_student_profile(
            con, uid, "New Student", "new.student@example.edu", "CSE")
        uid = users_repo.create_user(
            con, "prof.new", generate_password_hash("Examiner@123"),
            "Examiner", status="Pending")
        users_repo.create_examiner_profile(
            con, uid, "Prof. New Joiner", "prof.new@example.edu", "IT")

        # ---------------------------------------------------------- catalog --
        courses = {}
        for code, name, dept in [
            ("CS301", "Database Management Systems", "CSE"),
            ("CS302", "Operating Systems", "CSE"),
            ("IT305", "Web Technologies", "IT"),
            ("EC201", "Signals and Systems", "ECE"),
            ("ME210", "Thermodynamics", "MECH"),
        ]:
            courses[code] = catalog_repo.create_course(
                con, code, name, dept, f"Core course {code}.")

        exams = {}
        exam_specs = [
            ("CS301", "DBMS Practical Examination", "Practical"),
            ("CS302", "Operating Systems Viva", "Viva"),
            ("IT305", "Web Technologies Project Review", "Project"),
            ("EC201", "Signals and Systems Practical", "Practical"),
            ("ME210", "Thermodynamics Viva", "Viva"),
        ]
        rubric_specs = [
            ("Conceptual Understanding", 10, 30),
            ("Practical Execution", 10, 40),
            ("Analysis and Interpretation", 10, 20),
            ("Presentation and Communication", 10, 10),
        ]
        rubrics = {}
        for code, exam_name, exam_type in exam_specs:
            exam_id = catalog_repo.create_examination(
                con, courses[code], exam_name, exam_type,
                f"{exam_type} assessment for {code}.")
            exams[code] = exam_id
            rubrics[code] = [
                catalog_repo.create_rubric(con, exam_id, criterion, maximum, weight, "")
                for criterion, maximum, weight in rubric_specs
            ]

        # Assignments include cross-department pairings so the scheduler's
        # "different department" rule has feasible solutions in the demo.
        for username, code in [
            ("prof.mehta", "CS301"), ("prof.rao", "CS302"),
            ("prof.khan", "IT305"), ("prof.iyer", "EC201"),
            ("prof.das", "ME210"),
            ("prof.mehta", "IT305"), ("prof.khan", "CS301"),
            ("prof.iyer", "CS302"), ("prof.rao", "EC201"),
            ("prof.das", "IT305"),
        ]:
            catalog_repo.create_assignment(con, examiners[username], exams[code])

        catalog_repo.set_setting(con, "department_rule", "any")
        catalog_repo.set_setting(con, "booking_open", "1")

        # ------------------------------------------------- past slots/results --
        # Two past DBMS slots fully evaluated; marks vary per student and one
        # examiner trends lenient, so analytics + moderation have signal.
        past_plan = [
            # (examiner, day offset, [(student, [4 criterion marks]), ...])
            ("prof.mehta", -10, [
                ("aarav", [8, 9, 7, 8]), ("diya", [9, 9, 8, 9]),
                ("meera", [6, 7, 6, 7]), ("vikram", [5, 6, 5, 6]),
            ]),
            ("prof.khan", -9, [
                ("kabir", [10, 10, 9, 10]), ("sara", [9, 10, 10, 9]),
                ("rohan", [10, 9, 10, 10]), ("ananya", [9, 9, 9, 10]),
            ]),
            ("prof.rao", -7, [
                ("aarav", [7, 6, 7, 6]), ("meera", [8, 7, 8, 7]),
                ("diya", [6, 6, 5, 7]),
            ]),
        ]
        exam_for_past = ["CS301", "CS301", "CS302"]
        for (username, offset, entries), code in zip(past_plan, exam_for_past):
            slot_id = slots_repo.create_slot(
                con, exams[code], examiners[username], "A101", _d(offset),
                "10:00", "11:00", max_capacity=10)
            for student_name, marks in entries:
                booking_id = bookings_repo.create_booking(
                    con, students[student_name], slot_id, exams[code], "Evaluated")
                slots_repo.try_reserve_seat(con, slot_id)
                total, maximum, percentage = compute_weighted_percentage(
                    [(m, 10, w) for m, (_, _, w) in zip(marks, rubric_specs)])
                evaluation_id = evaluations_repo.create_evaluation(
                    con, booking_id, examiners[username],
                    total, maximum, percentage, "Seeded demo evaluation.")
                for rubric_id, mark in zip(rubrics[code], marks):
                    evaluations_repo.add_score(con, evaluation_id, rubric_id, mark)

        # ------------------------------------------------------ upcoming slots --
        upcoming = [
            # (code, examiner, day offset, start, end, room, capacity)
            ("EC201", "prof.iyer", 3, "10:00", "11:00", "A101", 2),   # will fill + waitlist
            ("CS301", "prof.mehta", 4, "10:00", "11:00", "A102", 10),
            ("CS302", "prof.rao", 5, "11:00", "12:00", "B201", 10),
            ("IT305", "prof.khan", 6, "14:00", "15:00", "C301", 8),
            ("IT305", "prof.mehta", 7, "10:00", "11:00", "C302", 8),
            ("ME210", "prof.das", 8, "11:00", "12:00", "D101", 10),
        ]
        slot_ids = []
        for code, username, offset, start, end, room, capacity in upcoming:
            slot_ids.append(slots_repo.create_slot(
                con, exams[code], examiners[username], room, _d(offset),
                start, end, capacity))

        # Fill the small EC201 slot (capacity 2) and waitlist a third student,
        # so cancelling one booking in the demo visibly promotes the waitlist.
        small_slot = slot_ids[0]
        for student_name in ("rohan", "ananya"):
            bookings_repo.create_booking(
                con, students[student_name], small_slot, exams["EC201"], "Booked")
            slots_repo.try_reserve_seat(con, small_slot)
        bookings_repo.create_booking(
            con, students["sara"], small_slot, exams["EC201"],
            "Waitlisted", waitlist_position=1)
        # A couple of ordinary upcoming bookings (students chosen so none
        # already holds an evaluated booking for the same examination).
        bookings_repo.create_booking(
            con, students["kabir"], slot_ids[2], exams["CS302"], "Booked")
        slots_repo.try_reserve_seat(con, slot_ids[2])
        bookings_repo.create_booking(
            con, students["aarav"], slot_ids[3], exams["IT305"], "Booked")
        slots_repo.try_reserve_seat(con, slot_ids[3])

        audit_repo.insert_audit(
            con, admin_id, "Seed Script (System)", "system.seeded", "system", None,
            "Demo data seeded: 1 admin, 5 examiners, 8 students, 5 courses, "
            "5 examinations, past evaluations and upcoming slots.")
    return ("Demo data seeded. Log in as admin/Admin@123, "
            "prof.mehta/Examiner@123 or aarav/Student@123.")


if __name__ == "__main__":
    import os

    from app.config import Config

    path = os.environ.get("DATABASE_PATH", Config.DATABASE_PATH)
    print(seed(Database(path)))
