"""Authentication helpers, RBAC decorators and CSRF protection.

CSRF approach (hand-rolled, ~30 lines, so it can be explained end-to-end):
a random token is stored in the server-side session; every HTML form embeds
it as a hidden field; a before-request hook rejects any POST whose submitted
token does not match (constant-time comparison). The JSON API is exempt
because it authenticates with a Bearer JWT header, not cookies, so there is
no ambient credential for a cross-site form to abuse.
"""
import secrets
from functools import wraps

from flask import abort, redirect, request, session, url_for

from .errors import PermissionDeniedError


# ------------------------------------------------------------------- CSRF --
def csrf_token() -> str:
    """Return the session CSRF token, creating it on first use.

    Exposed to templates as the `csrf_token()` global.
    """
    token = session.get("_csrf_token")
    if not token:
        token = secrets.token_urlsafe(32)
        session["_csrf_token"] = token
    return token


def validate_csrf() -> None:
    """before_request hook: reject POSTs with a missing/wrong token."""
    if request.method != "POST":
        return
    if request.path.startswith("/api/"):
        return  # JWT bearer auth, no cookie credential to forge
    expected = session.get("_csrf_token", "")
    submitted = request.form.get("csrf_token", "")
    if not expected or not secrets.compare_digest(expected, submitted):
        abort(400, description="Invalid or missing CSRF token. Please reload the form and try again.")


# ------------------------------------------------------------- current user --
def current_user() -> dict | None:
    """The logged-in user as stored in the session at login time, or None."""
    user = session.get("user")
    return user if isinstance(user, dict) else None


def login_user(user: dict) -> None:
    # Rotate the session contents on login to avoid session fixation: drop
    # anything pre-login, then store identity and a fresh CSRF token.
    session.clear()
    session["user"] = {
        "user_id": user["user_id"],
        "username": user["username"],
        "role": user["role"],
        "display_name": user.get("display_name") or user["username"],
        "department": user.get("department") or "",
        "student_id": user.get("student_id"),
        "examiner_id": user.get("examiner_id"),
    }
    session.permanent = True
    csrf_token()


def logout_user() -> None:
    session.clear()


# -------------------------------------------------------------- decorators --
def login_required(view):
    @wraps(view)
    def wrapped(*args, **kwargs):
        if current_user() is None:
            return redirect(url_for("auth.login", next=request.path))
        return view(*args, **kwargs)

    return wrapped


def role_required(*roles: str):
    """RBAC guard: only the named roles may reach the view (403 otherwise)."""

    def decorator(view):
        @wraps(view)
        def wrapped(*args, **kwargs):
            user = current_user()
            if user is None:
                return redirect(url_for("auth.login", next=request.path))
            if user["role"] not in roles:
                raise PermissionDeniedError(
                    f"This page is for {'/'.join(roles)} accounts only."
                )
            return view(*args, **kwargs)

        return wrapped

    return decorator
