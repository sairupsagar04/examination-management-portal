"""In-app notifications + email outbox persistence."""
from . import rows_to_dicts


def create_notification(con, user_id, title, body=""):
    cur = con.execute(
        "INSERT INTO notifications (user_id, title, body) VALUES (?, ?, ?)",
        (user_id, title, body),
    )
    return cur.lastrowid


def list_notifications(con, user_id, limit=50):
    return rows_to_dicts(
        con.execute(
            """SELECT * FROM notifications WHERE user_id = ?
               ORDER BY notification_id DESC LIMIT ?""",
            (user_id, limit),
        ).fetchall()
    )


def unread_count(con, user_id):
    return con.execute(
        "SELECT COUNT(*) AS n FROM notifications WHERE user_id = ? AND is_read = 0",
        (user_id,),
    ).fetchone()["n"]


def mark_read(con, notification_id, user_id):
    """Owner-scoped: a user can only mark their own notifications read."""
    con.execute(
        "UPDATE notifications SET is_read = 1 WHERE notification_id = ? AND user_id = ?",
        (notification_id, user_id),
    )


def mark_all_read(con, user_id):
    con.execute(
        "UPDATE notifications SET is_read = 1 WHERE user_id = ? AND is_read = 0",
        (user_id,),
    )


def enqueue_email(con, to_email, subject, body):
    if not to_email:
        return None
    cur = con.execute(
        "INSERT INTO email_outbox (to_email, subject, body) VALUES (?, ?, ?)",
        (to_email, subject, body),
    )
    return cur.lastrowid


def queued_emails(con, limit=50):
    return rows_to_dicts(
        con.execute(
            """SELECT * FROM email_outbox WHERE status = 'Queued'
               ORDER BY outbox_id LIMIT ?""",
            (limit,),
        ).fetchall()
    )


def mark_email(con, outbox_id, status):
    con.execute(
        """UPDATE email_outbox
           SET status = ?, sent_at = CASE WHEN ? = 'Sent' THEN datetime('now') ELSE sent_at END
           WHERE outbox_id = ?""",
        (status, status, outbox_id),
    )
