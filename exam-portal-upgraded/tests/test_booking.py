"""Booking, waitlist promotion, conflict detection, audit + notifications."""
import pytest

from app.errors import ConflictError, DomainError, PermissionDeniedError
from app.repositories import audit as audit_repo
from app.repositories import bookings as bookings_repo
from app.repositories import notifications as notif_repo
from app.repositories import slots as slots_repo
from app.services.booking_service import BookingService
from app.services.slot_service import SlotService
from tests.conftest import assign, future_date, make_exam, make_slot, make_user


@pytest.fixture()
def setup(db):
    examiner = make_user(db, "prof", "Examiner")
    _, exam_id, _ = make_exam(db)
    assign(db, examiner["examiner_id"], exam_id)
    return examiner, exam_id


def test_book_seat_happy_path(db, setup):
    examiner, exam_id = setup
    student = make_user(db, "stud1", "Student")
    slot_id = make_slot(db, exam_id, examiner["examiner_id"], capacity=2)

    booking = BookingService(db).book_slot(student, slot_id)
    assert booking["status"] == "Booked"
    with db.read() as con:
        slot = slots_repo.get_slot(con, slot_id)
    assert slot["available_seats"] == 1
    assert slot["status"] == "Available"


def test_full_slot_waitlists_in_order_and_promotes_on_cancel(db, setup):
    examiner, exam_id = setup
    slot_id = make_slot(db, exam_id, examiner["examiner_id"], capacity=1)
    first = make_user(db, "first", "Student")
    second = make_user(db, "second", "Student")
    third = make_user(db, "third", "Student")
    service = BookingService(db)

    b1 = service.book_slot(first, slot_id)
    b2 = service.book_slot(second, slot_id)
    b3 = service.book_slot(third, slot_id)
    assert (b1["status"], b2["status"], b3["status"]) == ("Booked", "Waitlisted", "Waitlisted")
    assert (b2["waitlist_position"], b3["waitlist_position"]) == (1, 2)
    with db.read() as con:
        assert slots_repo.get_slot(con, slot_id)["status"] == "Full"

    service.cancel_booking(first, b1["booking_id"])

    with db.read() as con:
        promoted = bookings_repo.get_booking(con, b2["booking_id"])
        still_waiting = bookings_repo.get_booking(con, b3["booking_id"])
        slot = slots_repo.get_slot(con, slot_id)
        # Promotion is audited and the promoted student is notified.
        actions = [e["action"] for e in audit_repo.list_audit(con, limit=50)]
        notes = notif_repo.list_notifications(con, second["user_id"])
    assert promoted["status"] == "Booked"
    assert still_waiting["status"] == "Waitlisted"
    assert slot["available_seats"] == 0 and slot["status"] == "Full"
    assert "booking.promoted" in actions
    assert any("seat opened" in n["title"].lower() for n in notes)


def test_one_active_booking_per_exam_enforced(db, setup):
    examiner, exam_id = setup
    student = make_user(db, "stud1", "Student")
    slot_a = make_slot(db, exam_id, examiner["examiner_id"], days_ahead=7)
    slot_b = make_slot(db, exam_id, examiner["examiner_id"], days_ahead=8)
    service = BookingService(db)
    service.book_slot(student, slot_a)
    with pytest.raises(ConflictError, match="already have an active booking"):
        service.book_slot(student, slot_b)


def test_rebook_after_cancel_same_slot(db, setup):
    examiner, exam_id = setup
    student = make_user(db, "stud1", "Student")
    slot_id = make_slot(db, exam_id, examiner["examiner_id"], capacity=1)
    service = BookingService(db)
    booking = service.book_slot(student, slot_id)
    service.cancel_booking(student, booking["booking_id"])
    rebooked = service.book_slot(student, slot_id)
    assert rebooked["status"] == "Booked"
    assert rebooked["booking_id"] == booking["booking_id"]  # row reused


def test_student_overlap_rejected(db, setup):
    examiner, exam_id = setup
    _, other_exam_id, _ = make_exam(db, code="CS302")
    assign(db, examiner["examiner_id"], other_exam_id)
    student = make_user(db, "stud1", "Student")
    slot_a = make_slot(db, exam_id, examiner["examiner_id"],
                       start="10:00", end="11:00", room="A101")
    slot_b = make_slot(db, other_exam_id, examiner["examiner_id"],
                       start="10:30", end="11:30", room="A102")
    service = BookingService(db)
    service.book_slot(student, slot_a)
    with pytest.raises(ConflictError, match="overlaps"):
        service.book_slot(student, slot_b)


def test_back_to_back_slots_do_not_overlap(db, setup):
    examiner, exam_id = setup
    _, other_exam_id, _ = make_exam(db, code="CS302")
    assign(db, examiner["examiner_id"], other_exam_id)
    student = make_user(db, "stud1", "Student")
    slot_a = make_slot(db, exam_id, examiner["examiner_id"], start="10:00", end="11:00")
    slot_b = make_slot(db, other_exam_id, examiner["examiner_id"],
                       start="11:00", end="12:00", room="A102")
    service = BookingService(db)
    service.book_slot(student, slot_a)
    assert service.book_slot(student, slot_b)["status"] == "Booked"


def test_cannot_cancel_someone_elses_booking(db, setup):
    examiner, exam_id = setup
    owner = make_user(db, "owner", "Student")
    other = make_user(db, "other", "Student")
    slot_id = make_slot(db, exam_id, examiner["examiner_id"])
    service = BookingService(db)
    booking = service.book_slot(owner, slot_id)
    with pytest.raises(PermissionDeniedError):
        service.cancel_booking(other, booking["booking_id"])


def test_examiner_slot_conflicts(db, setup):
    examiner, exam_id = setup
    slots = SlotService(db)
    slots.create_slot(examiner, exam_id, "A101", future_date(7),
                      "10:00", "11:00", 10)
    # Same examiner, overlapping time, different room -> rejected.
    with pytest.raises(ConflictError, match="already have a slot overlapping"):
        slots.create_slot(examiner, exam_id, "A102", future_date(7),
                          "10:30", "11:30", 10)
    # Different examiner, same room, overlapping time -> rejected.
    other = make_user(db, "prof2", "Examiner")
    assign(db, other["examiner_id"], exam_id)
    with pytest.raises(ConflictError, match="already booked"):
        slots.create_slot(other, exam_id, "A101", future_date(7),
                          "10:30", "11:30", 10)
    # Back-to-back in same room is fine.
    slots.create_slot(other, exam_id, "A101", future_date(7), "11:00", "12:00", 10)


def test_unassigned_examiner_cannot_create_slot(db, setup):
    _, exam_id = setup
    stranger = make_user(db, "stranger", "Examiner")
    with pytest.raises(PermissionDeniedError, match="not assigned"):
        SlotService(db).create_slot(stranger, exam_id, "A101", future_date(7),
                                    "10:00", "11:00", 10)


def test_closing_slot_cancels_bookings_and_notifies(db, setup):
    examiner, exam_id = setup
    student = make_user(db, "stud1", "Student")
    slot_id = make_slot(db, exam_id, examiner["examiner_id"], capacity=5)
    booking = BookingService(db).book_slot(student, slot_id)

    SlotService(db).close_slot(examiner, slot_id)

    with db.read() as con:
        assert bookings_repo.get_booking(con, booking["booking_id"])["status"] == "Cancelled"
        assert slots_repo.get_slot(con, slot_id)["status"] == "Closed"
        notes = notif_repo.list_notifications(con, student["user_id"])
    assert any("closed" in n["title"].lower() for n in notes)
    # Booking a closed slot is rejected.
    with pytest.raises(ConflictError, match="closed"):
        BookingService(db).book_slot(make_user(db, "late", "Student"), slot_id)


def test_audit_log_is_append_only(db, setup):
    import sqlite3
    examiner, exam_id = setup
    student = make_user(db, "stud1", "Student")
    slot_id = make_slot(db, exam_id, examiner["examiner_id"])
    BookingService(db).book_slot(student, slot_id)
    with db.write() as con:
        with pytest.raises(sqlite3.IntegrityError):
            con.execute("UPDATE audit_log SET summary = 'tampered'")
    with db.write() as con:
        with pytest.raises(sqlite3.IntegrityError):
            con.execute("DELETE FROM audit_log")


def test_booking_closed_by_admin_setting(db, setup):
    from app.repositories import catalog as catalog_repo
    examiner, exam_id = setup
    student = make_user(db, "stud1", "Student")
    slot_id = make_slot(db, exam_id, examiner["examiner_id"])
    with db.write() as con:
        catalog_repo.set_setting(con, "booking_open", "0")
    with pytest.raises(DomainError, match="Bookings are currently closed"):
        BookingService(db).book_slot(student, slot_id)
