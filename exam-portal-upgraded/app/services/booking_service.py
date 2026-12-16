"""Booking, waitlist and promotion — the concurrency-critical workflow.

How seat allocation stays correct under concurrency, in one paragraph:
every booking runs inside a BEGIN IMMEDIATE transaction, so writers are
serialised by SQLite; within it, the seat is taken with a single conditional
UPDATE (available_seats > 0 checked at write time), so even if the
transaction discipline were relaxed the database itself would still let
exactly one racer win the last seat. Losers are not errors — they join the
waitlist in join order. Cancellation frees the seat and promotes the first
eligible waitlisted student in the same transaction, so a seat is never
observable as free while a waitlist exists.
"""
import sqlite3
from datetime import date

from ..errors import ConflictError, DomainError, NotFoundError, PermissionDeniedError
from ..repositories import bookings as bookings_repo
from ..repositories import catalog as catalog_repo
from ..repositories import slots as slots_repo
from ..repositories import users as users_repo
from ..state_machines import assert_transition
from . import SYSTEM_ACTOR, audit_service, notification_service


class BookingService:
    def __init__(self, db):
        self.db = db

    # ---------------------------------------------------------------- book --
    def book_slot(self, actor, slot_id):
        """Book a seat, or join the waitlist if the slot is full.

        Returns the booking dict (status Booked or Waitlisted).
        """
        student_id = actor["student_id"]
        with self.db.write() as con:
            if catalog_repo.get_setting(con, "booking_open", "1") != "1":
                raise DomainError("Bookings are currently closed by the admin.")

            slot = slots_repo.get_slot(con, slot_id)
            if slot is None:
                raise NotFoundError("Slot not found.")
            if slot["status"] == "Closed":
                raise ConflictError("This slot has been closed.")
            if slot["exam_date"] < date.today().isoformat():
                raise ConflictError("This slot is in the past and cannot be booked.")

            existing = bookings_repo.get_active_booking_for_exam(
                con, student_id, slot["exam_id"])
            if existing is not None:
                raise ConflictError(
                    "You already have an active booking for this examination "
                    f"(status: {existing['status']}). Cancel it before booking another slot.")

            # A seat is only useful if the student can actually attend:
            # reject a confirmed booking that overlaps another confirmed one.
            # (Waitlist joins skip this check; it is re-checked at promotion.)
            seat_available = slot["status"] == "Available" and slot["available_seats"] > 0
            if seat_available and bookings_repo.student_has_overlap(
                    con, student_id, slot["exam_date"], slot["start_time"], slot["end_time"]):
                raise ConflictError(
                    "This slot overlaps another examination you have already booked.")

            if seat_available and slots_repo.try_reserve_seat(con, slot_id):
                status, position = "Booked", None
            else:
                # Full (or lost the race for the last seat): join the queue.
                status = "Waitlisted"
                position = bookings_repo.next_waitlist_position(con, slot_id)

            prior = bookings_repo.get_booking_for_student_slot(con, student_id, slot_id)
            try:
                if prior is not None:
                    # Re-booking a slot previously cancelled: reuse the row
                    # (UNIQUE(student_id, slot_id) forbids a second one).
                    bookings_repo.reactivate_booking(con, prior["booking_id"], status, position)
                    booking_id = prior["booking_id"]
                else:
                    booking_id = bookings_repo.create_booking(
                        con, student_id, slot_id, slot["exam_id"], status, position)
            except sqlite3.IntegrityError:
                # Partial unique index fired: a concurrent request created an
                # active booking for this exam first.
                raise ConflictError(
                    "You already have an active booking for this examination.")

            student = users_repo.get_student(con, student_id)
            if status == "Booked":
                summary = (f"{student['name']} booked '{slot['exam_name']}' "
                           f"({slot['course_code']}) on {slot['exam_date']} "
                           f"{slot['start_time']}-{slot['end_time']}, room {slot['room']}.")
                title = "Booking confirmed"
                body = (f"You are booked for {slot['exam_name']} ({slot['course_code']}) "
                        f"on {slot['exam_date']} at {slot['start_time']} in room {slot['room']}.")
            else:
                summary = (f"{student['name']} joined the waitlist for '{slot['exam_name']}' "
                           f"({slot['course_code']}) on {slot['exam_date']} "
                           f"{slot['start_time']} at position {position}.")
                title = "Added to waitlist"
                body = (f"The slot for {slot['exam_name']} ({slot['course_code']}) on "
                        f"{slot['exam_date']} at {slot['start_time']} is full. You are "
                        f"waitlist position {position}; we will notify you if a seat opens.")
            audit_service.record(con, actor, "booking.created", "booking", booking_id, summary)
            notification_service.notify(con, actor["user_id"], title, body,
                                        email=student["email"])
            return bookings_repo.get_booking(con, booking_id)

    # -------------------------------------------------------------- cancel --
    def cancel_booking(self, actor, booking_id):
        """Cancel a booking; promote the waitlist head if a seat freed up."""
        with self.db.write() as con:
            booking = bookings_repo.get_booking(con, booking_id)
            if booking is None:
                raise NotFoundError("Booking not found.")
            if actor["role"] == "Student" and booking["student_id"] != actor["student_id"]:
                raise PermissionDeniedError("You can only cancel your own bookings.")
            assert_transition("booking", booking["status"], "Cancelled")

            was_booked = booking["status"] == "Booked"
            bookings_repo.set_booking_status(con, booking_id, "Cancelled")
            audit_service.record(
                con, actor, "booking.cancelled", "booking", booking_id,
                f"{booking['student_name']} cancelled their {booking['status'].lower()} "
                f"booking for '{booking['exam_name']}' ({booking['course_code']}) on "
                f"{booking['exam_date']} {booking['start_time']}.")

            if was_booked:
                slots_repo.release_seat(con, booking["slot_id"])
                self._promote_waitlist_head(con, booking["slot_id"])
            return bookings_repo.get_booking(con, booking_id)

    def _promote_waitlist_head(self, con, slot_id):
        """Promote the first eligible waitlisted student into a freed seat.

        Runs inside the cancellation transaction. Candidates whose confirmed
        bookings now overlap this slot are skipped (they stay waitlisted) so
        one student's changed plans cannot block the queue forever.
        """
        slot = slots_repo.get_slot(con, slot_id)
        if slot is None or slot["status"] == "Closed":
            return
        for candidate in bookings_repo.waitlist_for_slot(con, slot_id):
            if bookings_repo.student_has_overlap(
                    con, candidate["student_id"], slot["exam_date"],
                    slot["start_time"], slot["end_time"]):
                continue
            if not slots_repo.try_reserve_seat(con, slot_id):
                return  # seat vanished (defensive; cannot happen in this txn)
            assert_transition("booking", candidate["status"], "Booked")
            bookings_repo.set_booking_status(con, candidate["booking_id"], "Booked")
            audit_service.record(
                con, SYSTEM_ACTOR, "booking.promoted", "booking", candidate["booking_id"],
                f"{candidate['student_name']} promoted from waitlist position "
                f"{candidate['waitlist_position']} to Booked for "
                f"'{slot['exam_name']}' ({slot['course_code']}) on "
                f"{slot['exam_date']} {slot['start_time']} after a cancellation.")
            student = users_repo.get_student(con, candidate["student_id"])
            notification_service.notify(
                con, candidate["student_user_id"],
                "A seat opened up — you are booked",
                f"Good news: you have been promoted from the waitlist for "
                f"{slot['exam_name']} ({slot['course_code']}) on {slot['exam_date']} "
                f"at {slot['start_time']} in room {slot['room']}.",
                email=student["email"] if student else None)
            return
