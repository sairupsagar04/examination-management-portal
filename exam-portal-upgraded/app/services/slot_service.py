"""Slot creation/closure with conflict detection."""
from ..errors import ConflictError, DomainError, NotFoundError, PermissionDeniedError
from ..repositories import bookings as bookings_repo
from ..repositories import catalog as catalog_repo
from ..repositories import slots as slots_repo
from ..state_machines import assert_transition
from . import audit_service, notification_service, validation


class SlotService:
    def __init__(self, db):
        self.db = db

    def create_slot(self, actor, exam_id, room, exam_date, start_time, end_time, max_capacity):
        """An examiner publishes a slot for an examination they are assigned to."""
        room = validation.require_text(room, "Room", 40)
        exam_date = validation.validate_date(exam_date, "Exam date")
        validation.require_future_date(exam_date, "Exam date")
        start_time = validation.validate_time(start_time, "Start time")
        end_time = validation.validate_time(end_time, "End time")
        validation.validate_time_window(start_time, end_time)
        max_capacity = validation.validate_positive_int(max_capacity, "Capacity", maximum=1000)
        examiner_id = actor["examiner_id"]

        with self.db.write() as con:
            exam = catalog_repo.get_examination(con, exam_id)
            if exam is None:
                raise NotFoundError("Examination not found.")
            if not catalog_repo.is_examiner_assigned(con, examiner_id, exam_id):
                raise PermissionDeniedError(
                    "You are not assigned to this examination. "
                    "Ask the admin to assign you before creating slots.")
            if slots_repo.examiner_has_overlap(con, examiner_id, exam_date, start_time, end_time):
                raise ConflictError(
                    "You already have a slot overlapping this time. "
                    "Examiners cannot be in two places at once.")
            if slots_repo.room_has_overlap(con, room, exam_date, start_time, end_time):
                raise ConflictError(
                    f"Room {room} is already booked for an overlapping slot at that time.")
            slot_id = slots_repo.create_slot(
                con, exam_id, examiner_id, room, exam_date, start_time, end_time, max_capacity)
            audit_service.record(
                con, actor, "slot.created", "slot", slot_id,
                f"Slot created for '{exam['exam_name']}' ({exam['course_code']}) on "
                f"{exam_date} {start_time}-{end_time}, room {room}, capacity {max_capacity}.")
        return slot_id

    def close_slot(self, actor, slot_id):
        """Close a slot and cancel its active bookings (with notifications).

        Admins may close any slot; examiners only their own. Cancellation of
        each booking is audited individually so the trail shows exactly who
        was affected.
        """
        with self.db.write() as con:
            slot = slots_repo.get_slot(con, slot_id)
            if slot is None:
                raise NotFoundError("Slot not found.")
            if actor["role"] == "Examiner" and slot["examiner_id"] != actor["examiner_id"]:
                raise PermissionDeniedError("You can only close your own slots.")
            assert_transition("slot", slot["status"], "Closed")
            slots_repo.set_slot_status(con, slot_id, "Closed")

            affected = bookings_repo.active_bookings_for_slot(con, slot_id)
            for booking in affected:
                assert_transition("booking", booking["status"], "Cancelled")
                bookings_repo.set_booking_status(con, booking["booking_id"], "Cancelled")
                audit_service.record(
                    con, actor, "booking.cancelled", "booking", booking["booking_id"],
                    f"Booking for {booking['student_name']} in '{slot['exam_name']}' "
                    f"cancelled because the slot was closed.")
                notification_service.notify(
                    con, booking["student_user_id"],
                    "Your exam slot was closed",
                    f"The slot for {slot['exam_name']} ({slot['course_code']}) on "
                    f"{slot['exam_date']} {slot['start_time']} was closed, so your "
                    f"booking was cancelled. Please book another slot.")

            audit_service.record(
                con, actor, "slot.closed", "slot", slot_id,
                f"Slot for '{slot['exam_name']}' on {slot['exam_date']} "
                f"{slot['start_time']}-{slot['end_time']} closed "
                f"({len(affected)} active booking(s) cancelled).")
        return slot
