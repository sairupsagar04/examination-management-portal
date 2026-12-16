"""Audit trail writes.

Every state change in the portal records one audit row inside the same
transaction as the change itself, so the trail can never claim something
happened that was rolled back (or miss something that committed).
"""
from ..repositories import audit as audit_repo
from . import actor_label


def record(con, actor, action, entity_type, entity_id, summary):
    audit_repo.insert_audit(
        con,
        actor_user_id=(actor or {}).get("user_id"),
        actor_label=actor_label(actor),
        action=action,
        entity_type=entity_type,
        entity_id=entity_id,
        summary=summary,
    )
