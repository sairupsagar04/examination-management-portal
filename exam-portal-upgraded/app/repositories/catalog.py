"""Courses, examinations, rubrics, assignments, settings, proposals."""
import json

from . import row_to_dict, rows_to_dicts

# ---------------------------------------------------------------- courses --
def list_courses(con):
    return rows_to_dicts(
        con.execute(
            """SELECT c.*,
                      (SELECT COUNT(*) FROM examinations e WHERE e.course_id = c.course_id)
                          AS exam_count
               FROM courses c ORDER BY c.course_code"""
        ).fetchall()
    )


def create_course(con, course_code, course_name, department, description):
    cur = con.execute(
        """INSERT INTO courses (course_code, course_name, department, description)
           VALUES (?, ?, ?, ?)""",
        (course_code, course_name, department, description),
    )
    return cur.lastrowid


def delete_course(con, course_id):
    con.execute("DELETE FROM courses WHERE course_id = ?", (course_id,))


def get_course(con, course_id):
    return row_to_dict(con.execute("SELECT * FROM courses WHERE course_id = ?", (course_id,)).fetchone())


# ------------------------------------------------------------ examinations --
_EXAM_SELECT = """
    SELECT e.*, c.course_code, c.course_name, c.department,
           (SELECT COUNT(*) FROM examination_rubrics r WHERE r.exam_id = e.exam_id)
               AS rubric_count,
           (SELECT COUNT(*) FROM examination_slots s WHERE s.exam_id = e.exam_id)
               AS slot_count
    FROM examinations e
    JOIN courses c ON c.course_id = e.course_id
"""


def list_examinations(con, active_only=False, limit=None, offset=0):
    sql = _EXAM_SELECT
    if active_only:
        sql += " WHERE e.status = 'Active'"
    sql += " ORDER BY c.course_code, e.exam_name"
    params = []
    if limit is not None:
        sql += " LIMIT ? OFFSET ?"
        params = [limit, offset]
    return rows_to_dicts(con.execute(sql, params).fetchall())


def count_examinations(con, active_only=False):
    sql = "SELECT COUNT(*) AS n FROM examinations"
    if active_only:
        sql += " WHERE status = 'Active'"
    return con.execute(sql).fetchone()["n"]


def get_examination(con, exam_id):
    return row_to_dict(con.execute(_EXAM_SELECT + " WHERE e.exam_id = ?", (exam_id,)).fetchone())


def create_examination(con, course_id, exam_name, exam_type, description):
    cur = con.execute(
        """INSERT INTO examinations (course_id, exam_name, exam_type, description)
           VALUES (?, ?, ?, ?)""",
        (course_id, exam_name, exam_type, description),
    )
    return cur.lastrowid


def delete_examination(con, exam_id):
    con.execute("DELETE FROM examinations WHERE exam_id = ?", (exam_id,))


def list_examinations_for_student(con):
    """Active exams with open-slot / seat aggregates for the student catalogue."""
    return rows_to_dicts(
        con.execute(
            """SELECT e.exam_id, e.exam_name, e.exam_type, e.description,
                      c.course_code, c.course_name, c.department,
                      COUNT(s.slot_id) AS open_slots,
                      COALESCE(SUM(s.available_seats), 0) AS seats_available
               FROM examinations e
               JOIN courses c ON c.course_id = e.course_id
               LEFT JOIN examination_slots s
                      ON s.exam_id = e.exam_id
                     AND s.status IN ('Available', 'Full')
                     AND s.exam_date >= date('now', 'localtime')
               WHERE e.status = 'Active'
               GROUP BY e.exam_id
               ORDER BY c.course_code, e.exam_name"""
        ).fetchall()
    )


# ----------------------------------------------------------------- rubrics --
def list_rubrics(con, exam_id):
    return rows_to_dicts(
        con.execute(
            "SELECT * FROM examination_rubrics WHERE exam_id = ? ORDER BY rubric_id",
            (exam_id,),
        ).fetchall()
    )


def create_rubric(con, exam_id, criterion_name, maximum_marks, weightage, description):
    cur = con.execute(
        """INSERT INTO examination_rubrics
               (exam_id, criterion_name, maximum_marks, weightage, description)
           VALUES (?, ?, ?, ?, ?)""",
        (exam_id, criterion_name, maximum_marks, weightage, description),
    )
    return cur.lastrowid


def get_rubric(con, rubric_id):
    return row_to_dict(
        con.execute("SELECT * FROM examination_rubrics WHERE rubric_id = ?", (rubric_id,)).fetchone()
    )


def delete_rubric(con, rubric_id):
    con.execute("DELETE FROM examination_rubrics WHERE rubric_id = ?", (rubric_id,))


# ------------------------------------------------------------- assignments --
def list_assignments(con):
    return rows_to_dicts(
        con.execute(
            """SELECT a.assignment_id, a.examiner_id, a.exam_id,
                      ex.name AS examiner_name, ex.department AS examiner_department,
                      e.exam_name, c.course_code
               FROM examiner_examinations a
               JOIN examiners ex ON ex.examiner_id = a.examiner_id
               JOIN examinations e ON e.exam_id = a.exam_id
               JOIN courses c ON c.course_id = e.course_id
               ORDER BY ex.name, c.course_code"""
        ).fetchall()
    )


def create_assignment(con, examiner_id, exam_id):
    cur = con.execute(
        "INSERT INTO examiner_examinations (examiner_id, exam_id) VALUES (?, ?)",
        (examiner_id, exam_id),
    )
    return cur.lastrowid


def delete_assignment(con, assignment_id):
    con.execute("DELETE FROM examiner_examinations WHERE assignment_id = ?", (assignment_id,))


def get_assignment(con, assignment_id):
    return row_to_dict(
        con.execute(
            "SELECT * FROM examiner_examinations WHERE assignment_id = ?", (assignment_id,)
        ).fetchone()
    )


def is_examiner_assigned(con, examiner_id, exam_id):
    row = con.execute(
        """SELECT 1 FROM examiner_examinations
           WHERE examiner_id = ? AND exam_id = ?""",
        (examiner_id, exam_id),
    ).fetchone()
    return row is not None


def list_assigned_exams(con, examiner_id):
    return rows_to_dicts(
        con.execute(
            """SELECT e.exam_id, e.exam_name, c.course_code
               FROM examiner_examinations a
               JOIN examinations e ON e.exam_id = a.exam_id
               JOIN courses c ON c.course_id = e.course_id
               WHERE a.examiner_id = ? AND e.status = 'Active'
               ORDER BY c.course_code""",
            (examiner_id,),
        ).fetchall()
    )


# ---------------------------------------------------------------- settings --
def get_setting(con, key, default=None):
    row = con.execute("SELECT value FROM portal_settings WHERE key = ?", (key,)).fetchone()
    return row["value"] if row else default


def set_setting(con, key, value):
    con.execute(
        """INSERT INTO portal_settings (key, value) VALUES (?, ?)
           ON CONFLICT(key) DO UPDATE SET value = excluded.value""",
        (key, value),
    )


def all_settings(con):
    return {r["key"]: r["value"] for r in con.execute("SELECT key, value FROM portal_settings")}


# --------------------------------------------------------------- proposals --
def create_proposal(con, created_by, payload: dict):
    cur = con.execute(
        "INSERT INTO schedule_proposals (created_by, payload_json) VALUES (?, ?)",
        (created_by, json.dumps(payload)),
    )
    return cur.lastrowid


def get_proposal(con, proposal_id):
    row = row_to_dict(
        con.execute(
            "SELECT * FROM schedule_proposals WHERE proposal_id = ?", (proposal_id,)
        ).fetchone()
    )
    if row:
        row["payload"] = json.loads(row.pop("payload_json"))
    return row


def set_proposal_status(con, proposal_id, status):
    con.execute(
        "UPDATE schedule_proposals SET status = ? WHERE proposal_id = ?",
        (status, proposal_id),
    )
