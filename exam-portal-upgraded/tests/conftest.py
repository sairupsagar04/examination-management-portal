"""Shared fixtures: isolated temp database per test + data factories."""
import os
import sys
from datetime import date, timedelta

import pytest
from werkzeug.security import generate_password_hash

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from app import create_app
from app.db import Database
from app.repositories import catalog as catalog_repo
from app.repositories import slots as slots_repo
from app.repositories import users as users_repo

PASSWORD = "Password@123"


@pytest.fixture()
def db(tmp_path):
    database = Database(str(tmp_path / "test.db"))
    database.init_schema()
    return database


@pytest.fixture()
def app(db):
    return create_app(overrides={
        "DATABASE_PATH": db.path,
        "SECRET_KEY": "test-secret",
        "TESTING": True,
    })


@pytest.fixture()
def client(app):
    return app.test_client()


# ------------------------------------------------------------- factories --
def future_date(days=7):
    return (date.today() + timedelta(days=days)).isoformat()


def make_user(db, username, role, name=None, department="CSE", status="Active"):
    """Create a user + profile; return the actor dict services expect."""
    with db.write() as con:
        user_id = users_repo.create_user(
            con, username, generate_password_hash(PASSWORD), role, status=status)
        student_id = examiner_id = None
        if role == "Student":
            student_id = users_repo.create_student_profile(
                con, user_id, name or username.title(),
                f"{username}@example.edu", department)
        elif role == "Examiner":
            examiner_id = users_repo.create_examiner_profile(
                con, user_id, name or username.title(),
                f"{username}@example.edu", department)
    return {
        "user_id": user_id, "username": username, "role": role,
        "display_name": name or username.title(), "department": department,
        "student_id": student_id, "examiner_id": examiner_id,
    }


def make_exam(db, code="CS301", department="CSE", rubrics=True):
    """Course + examination (+ 2 rubric criteria). Returns (course_id, exam_id, rubric_ids)."""
    with db.write() as con:
        course_id = catalog_repo.create_course(
            con, code, f"Course {code}", department, "")
        exam_id = catalog_repo.create_examination(
            con, course_id, f"{code} Practical", "Practical", "")
        rubric_ids = []
        if rubrics:
            rubric_ids.append(catalog_repo.create_rubric(
                con, exam_id, "Understanding", 10, 60, ""))
            rubric_ids.append(catalog_repo.create_rubric(
                con, exam_id, "Execution", 10, 40, ""))
    return course_id, exam_id, rubric_ids


def assign(db, examiner_id, exam_id):
    with db.write() as con:
        catalog_repo.create_assignment(con, examiner_id, exam_id)


def make_slot(db, exam_id, examiner_id, capacity=2, days_ahead=7,
              start="10:00", end="11:00", room="A101"):
    with db.write() as con:
        return slots_repo.create_slot(
            con, exam_id, examiner_id, room, future_date(days_ahead),
            start, end, capacity)


def login(client, username, password=PASSWORD):
    """Log in through the real form (exercises CSRF token handling)."""
    client.get("/login")
    with client.session_transaction() as sess:
        token = sess.get("_csrf_token", "")
    return client.post("/login", data={
        "username": username, "password": password, "csrf_token": token,
    })
