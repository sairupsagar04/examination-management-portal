"""Authentication, approval workflow, RBAC and CSRF."""
import pytest

from app.errors import ConflictError, DomainError
from app.repositories import users as users_repo
from app.services.auth_service import AuthService
from tests.conftest import PASSWORD, login, make_user


def test_register_creates_pending_user_with_hashed_password(db):
    auth = AuthService(db)
    user_id = auth.register("Test Student", "test.student", "test@example.edu",
                            "Password@123", "CSE", "Student")
    with db.read() as con:
        user = users_repo.get_user_by_id(con, user_id)
    assert user["status"] == "Pending"
    assert user["password_hash"] != "Password@123"
    assert user["password_hash"].startswith(("scrypt:", "pbkdf2:"))


def test_pending_user_cannot_login_until_approved(db):
    auth = AuthService(db)
    admin = make_user(db, "admin", "Admin")
    user_id = auth.register("Test Student", "test.student", "test@example.edu",
                            "Password@123", "CSE", "Student")
    with pytest.raises(DomainError, match="waiting for admin approval"):
        auth.authenticate("test.student", "Password@123")

    auth.approve_user(admin, user_id)
    user = auth.authenticate("test.student", "Password@123")
    assert user["username"] == "test.student"
    assert "password_hash" not in user


def test_rejected_user_cannot_login(db):
    auth = AuthService(db)
    admin = make_user(db, "admin", "Admin")
    user_id = auth.register("Test Student", "test.student", "test@example.edu",
                            "Password@123", "CSE", "Student")
    auth.reject_user(admin, user_id)
    with pytest.raises(DomainError, match="not approved"):
        auth.authenticate("test.student", "Password@123")


def test_wrong_password_and_unknown_user_same_error(db):
    auth = AuthService(db)
    make_user(db, "someone", "Student")
    with pytest.raises(DomainError, match="Invalid username/email or password"):
        auth.authenticate("someone", "wrong-password")
    with pytest.raises(DomainError, match="Invalid username/email or password"):
        auth.authenticate("nobody", "Password@123")


def test_duplicate_username_or_email_rejected(db):
    auth = AuthService(db)
    auth.register("First", "first.user", "first@example.edu",
                  "Password@123", "CSE", "Student")
    with pytest.raises(ConflictError):
        auth.register("Second", "first.user", "second@example.edu",
                      "Password@123", "CSE", "Student")
    with pytest.raises(ConflictError):
        auth.register("Second", "second.user", "first@example.edu",
                      "Password@123", "CSE", "Student")


def test_login_by_email_works(db):
    auth = AuthService(db)
    make_user(db, "emailuser", "Student")
    user = auth.authenticate("emailuser@example.edu", PASSWORD)
    assert user["username"] == "emailuser"


def test_rbac_student_cannot_open_admin_pages(db, client):
    make_user(db, "stud", "Student")
    response = login(client, "stud")
    assert response.status_code == 302
    assert client.get("/admin/dashboard").status_code == 403
    assert client.get("/examiner/dashboard").status_code == 403
    assert client.get("/student/dashboard").status_code == 200


def test_anonymous_redirected_to_login(client):
    response = client.get("/student/dashboard")
    assert response.status_code == 302
    assert "/login" in response.headers["Location"]


def test_post_without_csrf_token_rejected(db, client):
    make_user(db, "stud", "Student")
    response = client.post("/login", data={"username": "stud", "password": PASSWORD})
    assert response.status_code == 400
