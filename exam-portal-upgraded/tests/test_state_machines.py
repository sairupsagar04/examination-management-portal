"""State-machine transition rules."""
import pytest

from app.errors import InvalidTransitionError
from app.state_machines import assert_transition, can_transition


@pytest.mark.parametrize("entity,current,target", [
    ("user", "Pending", "Active"),
    ("user", "Pending", "Rejected"),
    ("booking", "Booked", "Cancelled"),
    ("booking", "Booked", "Evaluated"),
    ("booking", "Waitlisted", "Booked"),
    ("booking", "Waitlisted", "Cancelled"),
    ("slot", "Available", "Full"),
    ("slot", "Full", "Available"),
    ("slot", "Available", "Closed"),
    ("slot", "Full", "Closed"),
])
def test_legal_transitions(entity, current, target):
    assert can_transition(entity, current, target)
    assert_transition(entity, current, target)  # must not raise


@pytest.mark.parametrize("entity,current,target", [
    ("user", "Active", "Rejected"),
    ("user", "Rejected", "Active"),
    ("booking", "Cancelled", "Booked"),
    ("booking", "Evaluated", "Cancelled"),
    ("booking", "Waitlisted", "Evaluated"),
    ("slot", "Closed", "Available"),
    ("slot", "Closed", "Full"),
])
def test_illegal_transitions_rejected(entity, current, target):
    assert not can_transition(entity, current, target)
    with pytest.raises(InvalidTransitionError):
        assert_transition(entity, current, target)
