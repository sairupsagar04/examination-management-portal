"""Examination slot persistence, including the atomic seat allocation."""
from . import row_to_dict, rows_to_dicts

_SLOT_SELECT = """
    SELECT s.*, e.exam_name, c.course_code, c.course_name, c.department,
           ex.name AS examiner_name,
           (SELECT COUNT(*) FROM bookings b
             WHERE b.slot_id = s.slot_id AND b.status = 'Booked') AS booked_count,
           (SELECT COUNT(*) FROM bookings b
             WHERE b.slot_id = s.slot_id AND b.status = 'Waitlisted') AS waitlisted_count
    FROM examination_slots s
    JOIN examinations e ON e.exam_id = s.exam_id
    JOIN courses c ON c.course_id = e.course_id
    JOIN examiners ex ON ex.examiner_id = s.examiner_id
"""


def get_slot(con, slot_id):
    return row_to_dict(con.execute(_SLOT_SELECT + " WHERE s.slot_id = ?", (slot_id,)).fetchone())


def list_slots(con, exam_id=None, examiner_id=None, upcoming_only=False):
    sql = _SLOT_SELECT + " WHERE 1 = 1"
    params = []
    if exam_id is not None:
        sql += " AND s.exam_id = ?"
        params.append(exam_id)
    if examiner_id is not None:
        sql += " AND s.examiner_id = ?"
        params.append(examiner_id)
    if upcoming_only:
        sql += " AND s.exam_date >= date('now', 'localtime')"
    sql += " ORDER BY s.exam_date, s.start_time"
    return rows_to_dicts(con.execute(sql, params).fetchall())


def create_slot(con, exam_id, examiner_id, room, exam_date, start_time, end_time, max_capacity):
    cur = con.execute(
        """INSERT INTO examination_slots
               (exam_id, examiner_id, room, exam_date, start_time, end_time,
                max_capacity, available_seats, status)
           VALUES (?, ?, ?, ?, ?, ?, ?, ?, 'Available')""",
        (exam_id, examiner_id, room, exam_date, start_time, end_time,
         max_capacity, max_capacity),
    )
    return cur.lastrowid


def set_slot_status(con, slot_id, status):
    con.execute("UPDATE examination_slots SET status = ? WHERE slot_id = ?", (status, slot_id))


def try_reserve_seat(con, slot_id) -> bool:
    """Atomically take one seat. Returns True iff this caller got the seat.

    This single conditional UPDATE is the concurrency core of the portal:
    the WHERE clause re-checks availability at write time, so when many
    students race for the last seat the database serialises the updates and
    exactly one of them affects a row. No read-then-write race is possible.
    The status flips to 'Full' in the same statement when the last seat goes.
    """
    cur = con.execute(
        """UPDATE examination_slots
           SET available_seats = available_seats - 1,
               status = CASE WHEN available_seats - 1 = 0 THEN 'Full' ELSE status END
           WHERE slot_id = ?
             AND status = 'Available'
             AND available_seats > 0""",
        (slot_id,),
    )
    return cur.rowcount == 1


def release_seat(con, slot_id) -> None:
    """Give one seat back (cancellation), reopening a Full slot.

    A Closed slot stays Closed: freeing a seat must not resurrect a slot an
    admin/examiner deliberately closed.
    """
    con.execute(
        """UPDATE examination_slots
           SET available_seats = MIN(available_seats + 1, max_capacity),
               status = CASE WHEN status = 'Full' THEN 'Available' ELSE status END
           WHERE slot_id = ?""",
        (slot_id,),
    )


def examiner_has_overlap(con, examiner_id, exam_date, start_time, end_time, exclude_slot_id=None):
    """True if the examiner already has a non-closed slot overlapping the window.

    Interval overlap test: existing.start < new.end AND new.start < existing.end.
    Back-to-back slots (one ends exactly when the next starts) do not overlap.
    """
    sql = """
        SELECT 1 FROM examination_slots
        WHERE examiner_id = ? AND exam_date = ? AND status != 'Closed'
          AND start_time < ? AND ? < end_time
    """
    params = [examiner_id, exam_date, end_time, start_time]
    if exclude_slot_id is not None:
        sql += " AND slot_id != ?"
        params.append(exclude_slot_id)
    return con.execute(sql, params).fetchone() is not None


def room_has_overlap(con, room, exam_date, start_time, end_time):
    if not room:
        return False
    row = con.execute(
        """SELECT 1 FROM examination_slots
           WHERE room = ? AND exam_date = ? AND status != 'Closed'
             AND start_time < ? AND ? < end_time""",
        (room, exam_date, end_time, start_time),
    ).fetchone()
    return row is not None


def count_upcoming_slots(con):
    return con.execute(
        """SELECT COUNT(*) AS n FROM examination_slots
           WHERE exam_date >= date('now', 'localtime') AND status != 'Closed'"""
    ).fetchone()["n"]
