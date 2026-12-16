"""Criterion-wise rubric evaluation.

Scoring maths (kept in a pure function so it is trivially unit-testable):
each criterion contributes (marks / maximum) weighted by its weightage;
weights are normalised server-side, so admins do not have to make them sum
to exactly 100. If every weightage is 0, criteria count equally.
"""
from ..errors import ConflictError, DomainError, NotFoundError, PermissionDeniedError
from ..repositories import bookings as bookings_repo
from ..repositories import catalog as catalog_repo
from ..repositories import evaluations as evaluations_repo
from ..repositories import users as users_repo
from ..state_machines import assert_transition
from . import audit_service, notification_service, validation


def compute_weighted_percentage(scores):
    """scores: iterable of (marks_awarded, maximum_marks, weightage).

    Returns (total_marks, max_marks, percentage) with percentage in [0, 100].
    """
    scores = list(scores)
    if not scores:
        raise DomainError("At least one rubric criterion is required to evaluate.")
    total = sum(m for m, _, _ in scores)
    maximum = sum(mx for _, mx, _ in scores)
    total_weight = sum(w for _, _, w in scores)
    if total_weight > 0:
        fraction = sum((m / mx) * w for m, mx, w in scores) / total_weight
    else:
        fraction = sum(m / mx for m, mx, _ in scores) / len(scores)
    return total, maximum, round(fraction * 100, 2)


class EvaluationService:
    def __init__(self, db):
        self.db = db

    def get_evaluation_form(self, actor, booking_id):
        """Booking + rubrics for the evaluate page, with ownership checks."""
        with self.db.read() as con:
            booking = bookings_repo.get_booking(con, booking_id)
            if booking is None:
                raise NotFoundError("Booking not found.")
            self._assert_can_evaluate(actor, booking)
            rubrics = catalog_repo.list_rubrics(con, booking["exam_id"])
            return booking, rubrics

    def evaluate_booking(self, actor, booking_id, scores_by_rubric, remarks=""):
        """Record criterion scores; booking Booked -> Evaluated.

        scores_by_rubric: {rubric_id: marks} — must cover every criterion of
        the examination exactly, each within [0, maximum_marks].
        """
        remarks = validation.optional_text(remarks, 1000)
        with self.db.write() as con:
            booking = bookings_repo.get_booking(con, booking_id)
            if booking is None:
                raise NotFoundError("Booking not found.")
            self._assert_can_evaluate(actor, booking)
            assert_transition("booking", booking["status"], "Evaluated")
            if evaluations_repo.get_evaluation_for_booking(con, booking_id) is not None:
                raise ConflictError("This booking has already been evaluated.")

            rubrics = catalog_repo.list_rubrics(con, booking["exam_id"])
            if not rubrics:
                raise DomainError(
                    "This examination has no rubric criteria yet. "
                    "Ask the admin to add rubrics before evaluating.")

            parsed = []
            for rubric in rubrics:
                raw = scores_by_rubric.get(rubric["rubric_id"])
                if raw is None or raw == "":
                    raise DomainError(
                        f"Please enter marks for '{rubric['criterion_name']}'.")
                marks = validation.validate_non_negative_number(
                    raw, f"Marks for '{rubric['criterion_name']}'")
                if marks > rubric["maximum_marks"]:
                    raise DomainError(
                        f"Marks for '{rubric['criterion_name']}' cannot exceed "
                        f"{rubric['maximum_marks']:g}.")
                parsed.append((rubric, marks))

            total, maximum, percentage = compute_weighted_percentage(
                [(marks, r["maximum_marks"], r["weightage"]) for r, marks in parsed])

            evaluation_id = evaluations_repo.create_evaluation(
                con, booking_id, actor["examiner_id"], total, maximum, percentage, remarks)
            for rubric, marks in parsed:
                evaluations_repo.add_score(con, evaluation_id, rubric["rubric_id"], marks)
            bookings_repo.set_booking_status(con, booking_id, "Evaluated")

            audit_service.record(
                con, actor, "evaluation.recorded", "evaluation", evaluation_id,
                f"{booking['student_name']} evaluated for '{booking['exam_name']}' "
                f"({booking['course_code']}): {total:g}/{maximum:g} "
                f"({percentage:g}% weighted).")
            student = users_repo.get_student(con, booking["student_id"])
            notification_service.notify(
                con, booking["student_user_id"],
                "Your result is published",
                f"Your result for {booking['exam_name']} ({booking['course_code']}) "
                f"is {percentage:g}%. See My Results for the criterion breakdown.",
                email=student["email"] if student else None)
            return evaluation_id

    @staticmethod
    def _assert_can_evaluate(actor, booking):
        if actor["role"] != "Examiner" or booking["examiner_id"] != actor["examiner_id"]:
            raise PermissionDeniedError(
                "Only the examiner who conducted this slot can evaluate it.")
