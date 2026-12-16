"""Input validation helpers shared by web forms and the REST API.

All validation failures raise DomainError with a user-safe message, so both
surfaces report them identically. Nothing here trusts client input: lengths,
formats and ranges are all checked server-side.
"""
import re
from datetime import date, datetime

from ..errors import DomainError

_EMAIL_RE = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")
_USERNAME_RE = re.compile(r"^[a-z0-9_.-]{3,40}$")
_TIME_RE = re.compile(r"^([01]\d|2[0-3]):[0-5]\d$")


def require_text(value, field, max_length=200):
    value = (value or "").strip()
    if not value:
        raise DomainError(f"{field} is required.")
    if len(value) > max_length:
        raise DomainError(f"{field} must be at most {max_length} characters.")
    return value


def optional_text(value, max_length=1000):
    value = (value or "").strip()
    if len(value) > max_length:
        raise DomainError(f"Text must be at most {max_length} characters.")
    return value


def validate_username(value):
    username = require_text(value, "Username", 40).lower()
    if not _USERNAME_RE.match(username):
        raise DomainError(
            "Username must be 3-40 characters: lowercase letters, digits, '.', '_' or '-'."
        )
    return username


def validate_email(value):
    email = require_text(value, "Email", 120).lower()
    if not _EMAIL_RE.match(email):
        raise DomainError("Please enter a valid email address.")
    return email


def validate_password(value):
    if not value or len(value) < 8:
        raise DomainError("Password must be at least 8 characters long.")
    return value


def validate_date(value, field="Date"):
    value = require_text(value, field, 10)
    try:
        parsed = datetime.strptime(value, "%Y-%m-%d").date()
    except ValueError:
        raise DomainError(f"{field} must be a valid date (YYYY-MM-DD).")
    return parsed.isoformat()


def validate_time(value, field="Time"):
    value = require_text(value, field, 5)
    if not _TIME_RE.match(value):
        raise DomainError(f"{field} must be a valid 24-hour time (HH:MM).")
    return value


def validate_time_window(start_time, end_time):
    if end_time <= start_time:
        raise DomainError("End time must be after start time.")


def require_future_date(iso_date, field="Date"):
    if iso_date < date.today().isoformat():
        raise DomainError(f"{field} cannot be in the past.")


def validate_positive_int(value, field, maximum=100000):
    try:
        number = int(value)
    except (TypeError, ValueError):
        raise DomainError(f"{field} must be a whole number.")
    if number <= 0 or number > maximum:
        raise DomainError(f"{field} must be between 1 and {maximum}.")
    return number


def validate_non_negative_number(value, field):
    try:
        number = float(value)
    except (TypeError, ValueError):
        raise DomainError(f"{field} must be a number.")
    if number < 0:
        raise DomainError(f"{field} cannot be negative.")
    return number


def validate_choice(value, choices, field):
    if value not in choices:
        raise DomainError(f"{field} must be one of: {', '.join(choices)}.")
    return value
