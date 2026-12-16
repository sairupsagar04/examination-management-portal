"""Registration, authentication and the admin-approval workflow."""
import sqlite3

from werkzeug.security import check_password_hash, generate_password_hash

from ..errors import ConflictError, DomainError, NotFoundError
from ..repositories import users as users_repo
from ..state_machines import assert_transition
from . import audit_service, notification_service, validation


class AuthService:
    def __init__(self, db):
        self.db = db

    def register(self, name, username, email, password, department, role):
        """Create a Pending account; an admin must approve before login."""
        name = validation.require_text(name, "Name", 100)
        username = validation.validate_username(username)
        email = validation.validate_email(email)
        password = validation.validate_password(password)
        department = validation.require_text(department, "Department", 80)
        role = validation.validate_choice(role, ("Student", "Examiner"), "Role")

        # Hash before opening the transaction: hashing is deliberately slow
        # (~100ms) and must not hold the database write lock.
        password_hash = generate_password_hash(password)

        try:
            with self.db.write() as con:
                user_id = users_repo.create_user(con, username, password_hash, role)
                if role == "Student":
                    users_repo.create_student_profile(con, user_id, name, email, department)
                else:
                    users_repo.create_examiner_profile(con, user_id, name, email, department)
                audit_service.record(
                    con, {"user_id": user_id, "display_name": name, "role": role},
                    "user.registered", "user", user_id,
                    f"{name} registered as {role} ({department}); awaiting admin approval.",
                )
        except sqlite3.IntegrityError:
            raise ConflictError("That username or email is already registered.")
        return user_id

    def authenticate(self, identifier, password):
        """Return the user dict on success; raise DomainError otherwise.

        The error message is deliberately identical for unknown user and
        wrong password so the login form cannot be used to enumerate accounts.
        """
        identifier = (identifier or "").strip()
        if not identifier or not password:
            raise DomainError("Please enter your username/email and password.")
        with self.db.read() as con:
            user = users_repo.get_user_by_username_or_email(con, identifier)
        if user is None or not check_password_hash(user["password_hash"], password):
            raise DomainError("Invalid username/email or password.")
        if user["status"] == "Pending":
            raise DomainError("Your account is waiting for admin approval.")
        if user["status"] == "Rejected":
            raise DomainError("Your registration was not approved. Please contact the admin.")
        user.pop("password_hash", None)
        return user

    def approve_user(self, actor, user_id):
        self._transition_user(actor, user_id, "Active", "user.approved",
                              "approved", "Your account has been approved",
                              "You can now log in to the Examination Portal.")

    def reject_user(self, actor, user_id):
        self._transition_user(actor, user_id, "Rejected", "user.rejected",
                              "rejected", "Your registration was not approved",
                              "Please contact the examination office if this is a mistake.")

    def _transition_user(self, actor, user_id, target, action, verb, notif_title, notif_body):
        with self.db.write() as con:
            user = users_repo.get_user_by_id(con, user_id)
            if user is None:
                raise NotFoundError("User not found.")
            assert_transition("user", user["status"], target)
            users_repo.set_user_status(con, user_id, target, approved_by=actor["user_id"])
            audit_service.record(
                con, actor, action, "user", user_id,
                f"{user['display_name']} ({user['role']}) {verb}: "
                f"{user['status']} -> {target}.",
            )
            notification_service.notify(
                con, user_id, notif_title, notif_body, email=user["email"] or None
            )
