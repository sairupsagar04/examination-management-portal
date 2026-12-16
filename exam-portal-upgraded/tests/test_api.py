"""REST API: JWT auth, pagination, booking flow, error format."""
from tests.conftest import PASSWORD, assign, make_exam, make_slot, make_user


def _token(client, username):
    response = client.post("/api/v1/auth/login",
                           json={"username": username, "password": PASSWORD})
    assert response.status_code == 200
    return response.get_json()["token"]


def _auth(token):
    return {"Authorization": f"Bearer {token}"}


def test_login_bad_credentials_401(client, db):
    make_user(db, "stud1", "Student")
    response = client.post("/api/v1/auth/login",
                           json={"username": "stud1", "password": "nope-nope"})
    assert response.status_code == 401
    assert response.get_json()["error"]["code"] == "unauthorized"


def test_missing_and_invalid_token_401(client, db):
    assert client.get("/api/v1/examinations").status_code == 401
    response = client.get("/api/v1/examinations",
                          headers={"Authorization": "Bearer not-a-token"})
    assert response.status_code == 401


def test_examinations_pagination(client, db):
    make_user(db, "stud1", "Student")
    for code in ("CS301", "CS302", "CS303"):
        make_exam(db, code=code)
    token = _token(client, "stud1")
    page1 = client.get("/api/v1/examinations?page=1&per_page=2", headers=_auth(token))
    body = page1.get_json()
    assert page1.status_code == 200
    assert body["total"] == 3 and len(body["data"]) == 2
    page2 = client.get("/api/v1/examinations?page=2&per_page=2", headers=_auth(token))
    assert len(page2.get_json()["data"]) == 1


def test_api_booking_flow_and_cancel(client, db):
    examiner = make_user(db, "prof", "Examiner")
    make_user(db, "stud1", "Student")
    _, exam_id, _ = make_exam(db)
    assign(db, examiner["examiner_id"], exam_id)
    slot_id = make_slot(db, exam_id, examiner["examiner_id"], capacity=1)
    token = _token(client, "stud1")

    created = client.post("/api/v1/bookings", json={"slot_id": slot_id},
                          headers=_auth(token))
    assert created.status_code == 201
    booking = created.get_json()["data"]
    assert booking["status"] == "Booked"

    mine = client.get("/api/v1/my/bookings", headers=_auth(token)).get_json()
    assert mine["total"] == 1

    cancelled = client.delete(f"/api/v1/bookings/{booking['booking_id']}",
                              headers=_auth(token))
    assert cancelled.status_code == 200
    assert cancelled.get_json()["data"]["status"] == "Cancelled"


def test_api_role_restriction(client, db):
    make_user(db, "prof", "Examiner")
    token = _token(client, "prof")
    response = client.post("/api/v1/bookings", json={"slot_id": 1},
                           headers=_auth(token))
    assert response.status_code == 403
    assert response.get_json()["error"]["code"] == "permission_denied"


def test_api_validation_error_format(client, db):
    make_user(db, "stud1", "Student")
    token = _token(client, "stud1")
    response = client.post("/api/v1/bookings", json={}, headers=_auth(token))
    assert response.status_code == 400
    assert set(response.get_json()["error"]) == {"code", "message"}
