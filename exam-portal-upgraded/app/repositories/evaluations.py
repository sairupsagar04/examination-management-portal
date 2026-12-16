"""Evaluation + criterion-score persistence."""
from . import row_to_dict, rows_to_dicts


def create_evaluation(con, booking_id, examiner_id, total_marks, max_marks, percentage, remarks):
    cur = con.execute(
        """INSERT INTO evaluations
               (booking_id, examiner_id, total_marks, max_marks, percentage, remarks)
           VALUES (?, ?, ?, ?, ?, ?)""",
        (booking_id, examiner_id, total_marks, max_marks, percentage, remarks),
    )
    return cur.lastrowid


def add_score(con, evaluation_id, rubric_id, marks_awarded):
    con.execute(
        """INSERT INTO evaluation_scores (evaluation_id, rubric_id, marks_awarded)
           VALUES (?, ?, ?)""",
        (evaluation_id, rubric_id, marks_awarded),
    )


def get_evaluation_for_booking(con, booking_id):
    return row_to_dict(
        con.execute("SELECT * FROM evaluations WHERE booking_id = ?", (booking_id,)).fetchone()
    )


def list_results_for_student(con, student_id):
    """Evaluated bookings with per-criterion breakdown attached."""
    results = rows_to_dicts(
        con.execute(
            """SELECT ev.evaluation_id, ev.total_marks, ev.max_marks, ev.percentage,
                      ev.remarks, ev.created_at,
                      e.exam_name, c.course_code, s.exam_date,
                      ex.name AS examiner_name
               FROM evaluations ev
               JOIN bookings b ON b.booking_id = ev.booking_id
               JOIN examination_slots s ON s.slot_id = b.slot_id
               JOIN examinations e ON e.exam_id = b.exam_id
               JOIN courses c ON c.course_id = e.course_id
               JOIN examiners ex ON ex.examiner_id = ev.examiner_id
               WHERE b.student_id = ?
               ORDER BY s.exam_date DESC""",
            (student_id,),
        ).fetchall()
    )
    for result in results:
        result["scores"] = rows_to_dicts(
            con.execute(
                """SELECT r.criterion_name, r.maximum_marks, r.weightage,
                          sc.marks_awarded
                   FROM evaluation_scores sc
                   JOIN examination_rubrics r ON r.rubric_id = sc.rubric_id
                   WHERE sc.evaluation_id = ?
                   ORDER BY r.rubric_id""",
                (result["evaluation_id"],),
            ).fetchall()
        )
    return results


def count_evaluations_for_examiner(con, examiner_id):
    return con.execute(
        "SELECT COUNT(*) AS n FROM evaluations WHERE examiner_id = ?", (examiner_id,)
    ).fetchone()["n"]


def pending_evaluations_for_examiner(con, examiner_id):
    """Booked (not yet evaluated) students in this examiner's slots."""
    return con.execute(
        """SELECT COUNT(*) AS n FROM bookings b
           JOIN examination_slots s ON s.slot_id = b.slot_id
           WHERE s.examiner_id = ? AND b.status = 'Booked'""",
        (examiner_id,),
    ).fetchone()["n"]
