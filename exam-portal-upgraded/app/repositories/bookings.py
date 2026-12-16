"""Booking persistence."""
from . import row_to_dict, rows_to_dicts

_BOOKING_SELECT = """
    SELECT b.*, s.exam_date, s.start_time, s.end_time, s.room,
           e.exam_name, c.course_code, c.course_name,
           ex.name AS examiner_name, ex.examiner_id,
           st.name AS student_name, st.department AS student_department,
           st.user_id AS student_user_id,
           (SELECT COUNT(*) FROM evaluations ev WHERE ev.booking_id = b.booking_id)
               AS has_evaluation
    FROM bookings b
    JOIN examination_slots s ON s.slot_id = b.slot_id
    JOIN examinations e ON e.exam_id = b.exam_id
    JOIN courses c ON c.course_id = e.course_id
    JOIN examiners ex ON ex.examiner_id = s.examiner_id
    JOIN students st ON st.student_id = b.student_id
"""


def get_booking(con, booking_id):
    return row_to_dict(
        con.execute(_BOOKING_SELECT + " WHERE b.booking_id = ?", (booking_id,)).fetchone()
    )


def get_booking_for_student_slot(con, student_id, slot_id):
    return row_to_dict(
        con.execute(
            "SELECT * FROM bookings WHERE student_id = ? AND slot_id = ?",
            (student_id, slot_id),
        ).fetchone()
    )


def get_active_booking_for_exam(con, student_id, exam_id):
    return row_to_dict(
        con.execute(
            """SELECT * FROM bookings
               WHERE student_id = ? AND exam_id = ?
                 AND status IN ('Booked', 'Waitlisted', 'Evaluated')""",
            (student_id, exam_id),
        ).fetchone()
    )


def create_booking(con, student_id, slot_id, exam_id, status, waitlist_position=None):
    cur = con.execute(
        """INSERT INTO bookings (student_id, slot_id, exam_id, status, waitlist_position)
           VALUES (?, ?, ?, ?, ?)""",
        (student_id, slot_id, exam_id, status, waitlist_position),
    )
    return cur.lastrowid


def reactivate_booking(con, booking_id, status, waitlist_position=None):
    """Reuse a Cancelled row when the student re-books the same slot.

    UNIQUE(student_id, slot_id) forbids a second row, so re-booking flips the
    cancelled row back to an active status (the audit log keeps the history).
    """
    con.execute(
        """UPDATE bookings
           SET status = ?, waitlist_position = ?, updated_at = datetime('now')
           WHERE booking_id = ?""",
        (status, waitlist_position, booking_id),
    )


def set_booking_status(con, booking_id, status, waitlist_position=None):
    con.execute(
        """UPDATE bookings
           SET status = ?, waitlist_position = ?, updated_at = datetime('now')
           WHERE booking_id = ?""",
        (status, waitlist_position, booking_id),
    )


def next_waitlist_position(con, slot_id):
    row = con.execute(
        """SELECT COALESCE(MAX(waitlist_position), 0) + 1 AS pos
           FROM bookings WHERE slot_id = ? AND status = 'Waitlisted'""",
        (slot_id,),
    ).fetchone()
    return row["pos"]


def waitlist_for_slot(con, slot_id):
    """Waitlisted bookings in join order (the promotion queue)."""
    return rows_to_dicts(
        con.execute(
            _BOOKING_SELECT
            + """ WHERE b.slot_id = ? AND b.status = 'Waitlisted'
                  ORDER BY b.waitlist_position, b.booking_id""",
            (slot_id,),
        ).fetchall()
    )


def student_has_overlap(con, student_id, exam_date, start_time, end_time, exclude_booking_id=None):
    """True if the student holds a Booked slot overlapping the given window."""
    sql = """
        SELECT 1 FROM bookings b
        JOIN examination_slots s ON s.slot_id = b.slot_id
        WHERE b.student_id = ? AND b.status = 'Booked'
          AND s.exam_date = ? AND s.start_time < ? AND ? < s.end_time
    """
    params = [student_id, exam_date, end_time, start_time]
    if exclude_booking_id is not None:
        sql += " AND b.booking_id != ?"
        params.append(exclude_booking_id)
    return con.execute(sql, params).fetchone() is not None


def list_bookings_for_student(con, student_id):
    return rows_to_dicts(
        con.execute(
            _BOOKING_SELECT + " WHERE b.student_id = ? ORDER BY s.exam_date, s.start_time",
            (student_id,),
        ).fetchall()
    )


def list_bookings_for_examiner(con, examiner_id):
    return rows_to_dicts(
        con.execute(
            _BOOKING_SELECT
            + """ WHERE s.examiner_id = ? AND b.status IN ('Booked', 'Evaluated')
                  ORDER BY s.exam_date, s.start_time, st.name""",
            (examiner_id,),
        ).fetchall()
    )


def list_all_bookings(con, status=None, query=None, limit=200):
    sql = _BOOKING_SELECT + " WHERE 1 = 1"
    params = []
    if status:
        sql += " AND b.status = ?"
        params.append(status)
    if query:
        sql += " AND (st.name LIKE ? OR e.exam_name LIKE ? OR c.course_code LIKE ?)"
        like = f"%{query}%"
        params += [like, like, like]
    sql += " ORDER BY s.exam_date DESC, s.start_time LIMIT ?"
    params.append(limit)
    return rows_to_dicts(con.execute(sql, params).fetchall())


def active_bookings_for_slot(con, slot_id):
    return rows_to_dicts(
        con.execute(
            _BOOKING_SELECT
            + " WHERE b.slot_id = ? AND b.status IN ('Booked', 'Waitlisted')",
            (slot_id,),
        ).fetchall()
    )


def count_bookings(con, status=None):
    if status:
        return con.execute(
            "SELECT COUNT(*) AS n FROM bookings WHERE status = ?", (status,)
        ).fetchone()["n"]
    return con.execute("SELECT COUNT(*) AS n FROM bookings").fetchone()["n"]
