"""Service layer: business logic and transaction boundaries.

Routes (web blueprints and the REST API) are thin: they parse input, call a
service, and render/return the result. Services own validation, state-machine
checks, audit writes and notifications, and compose repository calls inside
one database transaction per business operation.

An "actor" is the dict stored in the session at login:
    {user_id, username, role, display_name, department, student_id, examiner_id}
System-initiated actions (waitlist promotion) use SYSTEM_ACTOR.
"""

SYSTEM_ACTOR = {
    "user_id": None,
    "username": "system",
    "role": "System",
    "display_name": "System",
    "department": "",
    "student_id": None,
    "examiner_id": None,
}


def actor_label(actor) -> str:
    if not actor:
        return "System"
    name = actor.get("display_name") or actor.get("username") or "Unknown"
    role = actor.get("role")
    return f"{name} ({role})" if role else name
