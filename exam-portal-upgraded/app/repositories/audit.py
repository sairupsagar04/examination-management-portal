"""Append-only audit log persistence (insert + read; never update/delete)."""
from . import rows_to_dicts


def insert_audit(con, actor_user_id, actor_label, action, entity_type, entity_id, summary):
    con.execute(
        """INSERT INTO audit_log
               (actor_user_id, actor_label, action, entity_type, entity_id, summary)
           VALUES (?, ?, ?, ?, ?, ?)""",
        (actor_user_id, actor_label, action, entity_type, entity_id, summary),
    )


def list_audit(con, action=None, entity_type=None, query=None, limit=25, offset=0):
    sql = "SELECT * FROM audit_log WHERE 1 = 1"
    params = []
    if action:
        sql += " AND action = ?"
        params.append(action)
    if entity_type:
        sql += " AND entity_type = ?"
        params.append(entity_type)
    if query:
        sql += " AND (summary LIKE ? OR actor_label LIKE ?)"
        like = f"%{query}%"
        params += [like, like]
    sql += " ORDER BY audit_id DESC LIMIT ? OFFSET ?"
    params += [limit, offset]
    return rows_to_dicts(con.execute(sql, params).fetchall())


def count_audit(con, action=None, entity_type=None, query=None):
    sql = "SELECT COUNT(*) AS n FROM audit_log WHERE 1 = 1"
    params = []
    if action:
        sql += " AND action = ?"
        params.append(action)
    if entity_type:
        sql += " AND entity_type = ?"
        params.append(entity_type)
    if query:
        sql += " AND (summary LIKE ? OR actor_label LIKE ?)"
        like = f"%{query}%"
        params += [like, like]
    return con.execute(sql, params).fetchone()["n"]


def distinct_actions(con):
    return [r["action"] for r in con.execute(
        "SELECT DISTINCT action FROM audit_log ORDER BY action")]


def distinct_entity_types(con):
    return [r["entity_type"] for r in con.execute(
        "SELECT DISTINCT entity_type FROM audit_log ORDER BY entity_type")]


def recent_audit(con, limit=8):
    return rows_to_dicts(
        con.execute(
            "SELECT * FROM audit_log ORDER BY audit_id DESC LIMIT ?", (limit,)
        ).fetchall()
    )
