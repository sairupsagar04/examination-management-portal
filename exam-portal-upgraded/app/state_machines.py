"""Explicit state machines for the portal's workflow entities.

Every status change in the system goes through `assert_transition`, so an
illegal move (e.g. evaluating a cancelled booking, approving an already
rejected user) is rejected in one place with a clear error instead of being
scattered as ad-hoc if-checks across routes. The same states are enforced by
CHECK constraints in schema.sql; this module enforces which *moves* are legal.

State diagrams
--------------
User:     Pending --approve--> Active
          Pending --reject-->  Rejected        (terminal)

Booking:  (create) --> Booked -----evaluate----> Evaluated  (terminal)
          (create) --> Waitlisted --promote----> Booked
          Booked / Waitlisted --cancel--> Cancelled (terminal for that row;
          the student may create a fresh booking afterwards)

Slot:     Available --last seat taken--> Full
          Full --seat freed--> Available
          Available / Full --admin or examiner closes--> Closed (terminal)
"""
from .errors import InvalidTransitionError

USER_TRANSITIONS = {
    "Pending": {"Active", "Rejected"},
    "Active": set(),
    "Rejected": set(),
}

BOOKING_TRANSITIONS = {
    "Booked": {"Cancelled", "Evaluated"},
    "Waitlisted": {"Booked", "Cancelled"},
    "Cancelled": set(),
    "Evaluated": set(),
}

SLOT_TRANSITIONS = {
    "Available": {"Full", "Closed"},
    "Full": {"Available", "Closed"},
    "Closed": set(),
}

_MACHINES = {
    "user": USER_TRANSITIONS,
    "booking": BOOKING_TRANSITIONS,
    "slot": SLOT_TRANSITIONS,
}


def can_transition(entity: str, current: str, target: str) -> bool:
    return target in _MACHINES[entity].get(current, set())


def assert_transition(entity: str, current: str, target: str) -> None:
    """Raise InvalidTransitionError unless current -> target is legal."""
    if not can_transition(entity, current, target):
        raise InvalidTransitionError(entity, current, target)
