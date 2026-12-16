"""Rubric scoring maths + evaluation workflow."""
import pytest

from app.errors import ConflictError, DomainError, PermissionDeniedError
from app.repositories import bookings as bookings_repo
from app.repositories import evaluations as evaluations_repo
from app.services.booking_service import BookingService
from app.services.evaluation_service import (
    EvaluationService,
    compute_weighted_percentage,
)
from tests.conftest import assign, make_exam, make_slot, make_user


def test_weighted_percentage_maths():
    # (marks, maximum, weight): 8/10 at weight 60, 5/10 at weight 40
    total, maximum, pct = compute_weighted_percentage([(8, 10, 60), (5, 10, 40)])
    assert (total, maximum) == (13, 20)
    assert pct == pytest.approx(0.8 * 60 + 0.5 * 40)  # 68.0


def test_weights_are_normalised():
    # Weights need not sum to 100: 3:1 ratio here.
    _, _, pct = compute_weighted_percentage([(10, 10, 3), (0, 10, 1)])
    assert pct == pytest.approx(75.0)


def test_zero_weights_count_equally():
    _, _, pct = compute_weighted_percentage([(10, 10, 0), (0, 10, 0)])
    assert pct == pytest.approx(50.0)


@pytest.fixture()
def booked(db):
    examiner = make_user(db, "prof", "Examiner")
    _, exam_id, rubric_ids = make_exam(db)
    assign(db, examiner["examiner_id"], exam_id)
    student = make_user(db, "stud1", "Student")
    slot_id = make_slot(db, exam_id, examiner["examiner_id"])
    booking = BookingService(db).book_slot(student, slot_id)
    return examiner, student, exam_id, rubric_ids, booking


def test_evaluate_booking_end_to_end(db, booked):
    examiner, student, exam_id, rubric_ids, booking = booked
    service = EvaluationService(db)
    service.evaluate_booking(
        examiner, booking["booking_id"],
        {rubric_ids[0]: 8, rubric_ids[1]: 5}, remarks="Good grasp.")

    with db.read() as con:
        updated = bookings_repo.get_booking(con, booking["booking_id"])
        evaluation = evaluations_repo.get_evaluation_for_booking(con, booking["booking_id"])
        results = evaluations_repo.list_results_for_student(con, student["student_id"])
    assert updated["status"] == "Evaluated"
    assert evaluation["total_marks"] == 13
    assert evaluation["percentage"] == pytest.approx(68.0)
    assert len(results) == 1
    assert len(results[0]["scores"]) == 2  # criterion breakdown stored


def test_evaluate_twice_rejected(db, booked):
    examiner, _, _, rubric_ids, booking = booked
    service = EvaluationService(db)
    scores = {rubric_ids[0]: 8, rubric_ids[1]: 5}
    service.evaluate_booking(examiner, booking["booking_id"], scores)
    with pytest.raises((ConflictError, DomainError)):
        service.evaluate_booking(examiner, booking["booking_id"], scores)


def test_marks_above_maximum_rejected(db, booked):
    examiner, _, _, rubric_ids, booking = booked
    with pytest.raises(DomainError, match="cannot exceed"):
        EvaluationService(db).evaluate_booking(
            examiner, booking["booking_id"],
            {rubric_ids[0]: 11, rubric_ids[1]: 5})


def test_missing_criterion_rejected(db, booked):
    examiner, _, _, rubric_ids, booking = booked
    with pytest.raises(DomainError, match="Please enter marks"):
        EvaluationService(db).evaluate_booking(
            examiner, booking["booking_id"], {rubric_ids[0]: 8})


def test_other_examiner_cannot_evaluate(db, booked):
    _, _, _, rubric_ids, booking = booked
    other = make_user(db, "prof2", "Examiner")
    with pytest.raises(PermissionDeniedError):
        EvaluationService(db).evaluate_booking(
            other, booking["booking_id"], {rubric_ids[0]: 8, rubric_ids[1]: 5})
