"""User / student / examiner persistence."""
from . import row_to_dict, rows_to_dicts

# Joined view of a user with their role profile, used at login and in lists.
_USER_SELECT = """
    SELECT u.user_id, u.username, u.password_hash, u.role, u.status,
           u.created_at, u.approved_at,
           s.student_id, e.examiner_id,
           COALESCE(s.name, e.name, u.username) AS display_name,
           COALESCE(s.email, e.email, '')       AS email,
           COALESCE(s.department, e.department, '') AS department
    FROM users u
    LEFT JOIN students  s ON s.user_id = u.user_id
    LEFT JOIN examiners e ON e.user_id = u.user_id
"""


def get_user_by_id(con, user_id):
    return row_to_dict(con.execute(_USER_SELECT + " WHERE u.user_id = ?", (user_id,)).fetchone())


def get_user_by_username_or_email(con, identifier):
    """Login accepts username or email, case-insensitively."""
    return row_to_dict(
        con.execute(
            _USER_SELECT
            + """ WHERE lower(u.username) = lower(?)
                     OR lower(COALESCE(s.email, e.email, '')) = lower(?)""",
            (identifier, identifier),
        ).fetchone()
    )


def create_user(con, username, password_hash, role, status="Pending"):
    cur = con.execute(
        "INSERT INTO users (username, password_hash, role, status) VALUES (?, ?, ?, ?)",
        (username, password_hash, role, status),
    )
    return cur.lastrowid


def create_student_profile(con, user_id, name, email, department):
    cur = con.execute(
        "INSERT INTO students (user_id, name, email, department) VALUES (?, ?, ?, ?)",
        (user_id, name, email, department),
    )
    return cur.lastrowid


def create_examiner_profile(con, user_id, name, email, department, max_weekly_load=10):
    cur = con.execute(
        """INSERT INTO examiners (user_id, name, email, department, max_weekly_load)
           VALUES (?, ?, ?, ?, ?)""",
        (user_id, name, email, department, max_weekly_load),
    )
    return cur.lastrowid


def set_user_status(con, user_id, status, approved_by=None):
    if status == "Active":
        con.execute(
            """UPDATE users SET status = ?, approved_at = datetime('now'), approved_by = ?
               WHERE user_id = ?""",
            (status, approved_by, user_id),
        )
    else:
        con.execute("UPDATE users SET status = ? WHERE user_id = ?", (status, user_id))


def list_pending_users(con):
    return rows_to_dicts(
        con.execute(_USER_SELECT + " WHERE u.status = 'Pending' ORDER BY u.created_at").fetchall()
    )


def count_users_by_role(con, role, status="Active"):
    row = con.execute(
        "SELECT COUNT(*) AS n FROM users WHERE role = ? AND status = ?", (role, status)
    ).fetchone()
    return row["n"]


def get_student(con, student_id):
    return row_to_dict(
        con.execute(
            """SELECT s.*, u.username FROM students s
               JOIN users u ON u.user_id = s.user_id WHERE s.student_id = ?""",
            (student_id,),
        ).fetchone()
    )


def update_student_profile(con, student_id, name, email, department):
    con.execute(
        "UPDATE students SET name = ?, email = ?, department = ? WHERE student_id = ?",
        (name, email, department, student_id),
    )


def list_examiners(con, active_only=True):
    sql = """
        SELECT e.examiner_id, e.user_id, e.name, e.email, e.department,
               e.max_weekly_load, u.status
        FROM examiners e JOIN users u ON u.user_id = e.user_id
    """
    if active_only:
        sql += " WHERE u.status = 'Active'"
    sql += " ORDER BY e.name"
    return rows_to_dicts(con.execute(sql).fetchall())


def get_examiner(con, examiner_id):
    return row_to_dict(
        con.execute(
            """SELECT e.*, u.username, u.status FROM examiners e
               JOIN users u ON u.user_id = e.user_id WHERE e.examiner_id = ?""",
            (examiner_id,),
        ).fetchone()
    )


def list_examiner_availability(con, examiner_id):
    return rows_to_dicts(
        con.execute(
            """SELECT weekday, start_time, end_time FROM examiner_availability
               WHERE examiner_id = ? ORDER BY weekday, start_time""",
            (examiner_id,),
        ).fetchall()
    )


def add_examiner_availability(con, examiner_id, weekday, start_time, end_time):
    con.execute(
        """INSERT INTO examiner_availability (examiner_id, weekday, start_time, end_time)
           VALUES (?, ?, ?, ?)""",
        (examiner_id, weekday, start_time, end_time),
    )
