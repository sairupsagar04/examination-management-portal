"""REST API v1 with JWT bearer authentication.

Conventions:
* Success: the resource (or {"data": [...], "page", "per_page", "total"}
  for paginated lists).
* Error:   {"error": {"code": <stable string>, "message": <human text>}}
  with a matching HTTP status (400/401/403/404/409).
* Auth: POST /api/v1/auth/login {username, password} -> {token, user};
  send the token as `Authorization: Bearer <token>` (HS256, 1h default).
"""
import time
from functools import wraps

import jwt
from flask import Blueprint, current_app, jsonify, request

from ..errors import DomainError, PermissionDeniedError
from ..repositories import bookings as bookings_repo
from ..repositories import catalog as catalog_repo
from ..repositories import evaluations as evaluations_repo
from ..repositories import slots as slots_repo
from . import db, services

bp = Blueprint("api", __name__, url_prefix="/api/v1")


def _error(exc: DomainError):
    return jsonify({"error": {"code": exc.code, "message": exc.message}}), exc.status


def _issue_token(user) -> str:
    now = int(time.time())
    payload = {
        "sub": str(user["user_id"]),
        "username": user["username"],
        "role": user["role"],
        "student_id": user.get("student_id"),
        "examiner_id": user.get("examiner_id"),
        "display_name": user.get("display_name"),
        "iat": now,
        "exp": now + current_app.config["JWT_EXPIRY_SECONDS"],
    }
    return jwt.encode(payload, current_app.config["JWT_SECRET"], algorithm="HS256")


def jwt_required(*roles):
    """Authenticate the Bearer token; optionally restrict to roles.

    The decoded claims become the same 'actor' dict the web layer uses, so
    services cannot tell (or care) which surface called them.
    """

    def decorator(view):
        @wraps(view)
        def wrapped(*args, **kwargs):
            header = request.headers.get("Authorization", "")
            if not header.startswith("Bearer "):
                return _error(DomainError(
                    "Missing Bearer token.", code="unauthorized", status=401))
            try:
                claims = jwt.decode(
                    header[len("Bearer "):],
                    current_app.config["JWT_SECRET"],
                    algorithms=["HS256"],
                )
            except jwt.ExpiredSignatureError:
                return _error(DomainError(
                    "Token has expired; please log in again.",
                    code="token_expired", status=401))
            except jwt.InvalidTokenError:
                return _error(DomainError(
                    "Invalid token.", code="unauthorized", status=401))
            actor = {
                "user_id": int(claims["sub"]),
                "username": claims.get("username"),
                "role": claims.get("role"),
                "display_name": claims.get("display_name"),
                "department": "",
                "student_id": claims.get("student_id"),
                "examiner_id": claims.get("examiner_id"),
            }
            if roles and actor["role"] not in roles:
                return _error(PermissionDeniedError(
                    f"This endpoint is for {'/'.join(roles)} accounts only."))
            return view(actor, *args, **kwargs)

        return wrapped

    return decorator


def _pagination():
    page = max(request.args.get("page", 1, type=int), 1)
    per_page = min(max(request.args.get("per_page", 20, type=int), 1), 100)
    return page, per_page


@bp.post("/auth/login")
def login():
    body = request.get_json(silent=True) or {}
    try:
        user = services()["auth"].authenticate(
            body.get("username", ""), body.get("password", ""))
    except DomainError as exc:
        # Bad credentials are 401 on the API surface.
        return _error(DomainError(exc.message, code="unauthorized", status=401))
    return jsonify({
        "token": _issue_token(user),
        "user": {
            "user_id": user["user_id"], "username": user["username"],
            "role": user["role"], "display_name": user["display_name"],
        },
    })


@bp.get("/examinations")
@jwt_required()
def list_examinations(actor):
    page, per_page = _pagination()
    with db().read() as con:
        total = catalog_repo.count_examinations(con, active_only=True)
        exams = catalog_repo.list_examinations(
            con, active_only=True, limit=per_page, offset=(page - 1) * per_page)
    return jsonify({
        "data": [
            {k: e[k] for k in ("exam_id", "exam_name", "exam_type", "description",
                               "course_code", "course_name", "department", "status")}
            for e in exams
        ],
        "page": page, "per_page": per_page, "total": total,
    })


@bp.get("/examinations/<int:exam_id>/slots")
@jwt_required()
def list_slots(actor, exam_id):
    with db().read() as con:
        exam = catalog_repo.get_examination(con, exam_id)
        if exam is None:
            return _error(DomainError("Examination not found.",
                                      code="not_found", status=404))
        slot_list = slots_repo.list_slots(con, exam_id=exam_id, upcoming_only=True)
    return jsonify({
        "data": [
            {k: s[k] for k in ("slot_id", "exam_id", "examiner_name", "room",
                               "exam_date", "start_time", "end_time",
                               "max_capacity", "available_seats", "status")}
            for s in slot_list
        ],
        "page": 1, "per_page": len(slot_list), "total": len(slot_list),
    })


@bp.post("/bookings")
@jwt_required("Student")
def create_booking(actor):
    body = request.get_json(silent=True) or {}
    slot_id = body.get("slot_id")
    if not isinstance(slot_id, int):
        return _error(DomainError("slot_id (integer) is required.",
                                  code="validation_error", status=400))
    try:
        booking = services()["booking"].book_slot(actor, slot_id)
    except DomainError as exc:
        return _error(exc)
    return jsonify({"data": _booking_json(booking)}), 201


@bp.delete("/bookings/<int:booking_id>")
@jwt_required("Student")
def cancel_booking(actor, booking_id):
    try:
        booking = services()["booking"].cancel_booking(actor, booking_id)
    except DomainError as exc:
        return _error(exc)
    return jsonify({"data": _booking_json(booking)})


@bp.get("/my/bookings")
@jwt_required("Student")
def my_bookings(actor):
    with db().read() as con:
        booking_list = bookings_repo.list_bookings_for_student(con, actor["student_id"])
    return jsonify({
        "data": [_booking_json(b) for b in booking_list],
        "page": 1, "per_page": len(booking_list), "total": len(booking_list),
    })


@bp.get("/my/results")
@jwt_required("Student")
def my_results(actor):
    with db().read() as con:
        results = evaluations_repo.list_results_for_student(con, actor["student_id"])
    return jsonify({
        "data": results,
        "page": 1, "per_page": len(results), "total": len(results),
    })


def _booking_json(booking):
    keys = ("booking_id", "slot_id", "exam_id", "exam_name", "course_code",
            "exam_date", "start_time", "end_time", "room", "examiner_name",
            "status", "waitlist_position", "created_at")
    return {k: booking.get(k) for k in keys}
