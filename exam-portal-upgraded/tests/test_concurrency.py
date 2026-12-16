"""Concurrency: many students race for seats; the database decides.

This is the test to show in the interview. N threads book the same slot at
the same moment. Exactly `capacity` of them must end up Booked, everyone
else Waitlisted with unique positions, and available_seats must land on
exactly 0 — never negative, never oversold.
"""
import threading

from app.repositories import bookings as bookings_repo
from app.repositories import slots as slots_repo
from app.services.booking_service import BookingService
from tests.conftest import assign, make_exam, make_slot, make_user


def _race(db, slot_id, students):
    service = BookingService(db)
    barrier = threading.Barrier(len(students))
    results, errors = [], []

    def attempt(student):
        try:
            barrier.wait(timeout=10)  # release all threads together
            results.append(service.book_slot(student, slot_id))
        except Exception as exc:  # collected, asserted below
            errors.append(exc)

    threads = [threading.Thread(target=attempt, args=(s,)) for s in students]
    for t in threads:
        t.start()
    for t in threads:
        t.join(timeout=30)
    return results, errors


def test_race_for_last_seat_exactly_one_wins(db):
    examiner = make_user(db, "prof", "Examiner")
    _, exam_id, _ = make_exam(db)
    assign(db, examiner["examiner_id"], exam_id)
    slot_id = make_slot(db, exam_id, examiner["examiner_id"], capacity=1)
    students = [make_user(db, f"racer{i}", "Student") for i in range(20)]

    results, errors = _race(db, slot_id, students)

    assert errors == []
    booked = [r for r in results if r["status"] == "Booked"]
    waitlisted = [r for r in results if r["status"] == "Waitlisted"]
    assert len(booked) == 1
    assert len(waitlisted) == 19
    positions = sorted(r["waitlist_position"] for r in waitlisted)
    assert positions == list(range(1, 20))  # unique, gapless join order
    with db.read() as con:
        slot = slots_repo.get_slot(con, slot_id)
    assert slot["available_seats"] == 0
    assert slot["status"] == "Full"


def test_race_for_five_seats(db):
    examiner = make_user(db, "prof", "Examiner")
    _, exam_id, _ = make_exam(db)
    assign(db, examiner["examiner_id"], exam_id)
    slot_id = make_slot(db, exam_id, examiner["examiner_id"], capacity=5)
    students = [make_user(db, f"racer{i}", "Student") for i in range(25)]

    results, errors = _race(db, slot_id, students)

    assert errors == []
    assert sum(1 for r in results if r["status"] == "Booked") == 5
    assert sum(1 for r in results if r["status"] == "Waitlisted") == 20
    with db.read() as con:
        slot = slots_repo.get_slot(con, slot_id)
        active = bookings_repo.active_bookings_for_slot(con, slot_id)
    assert slot["available_seats"] == 0
    assert len(active) == 25
