"""Student pages: catalogue, booking/waitlist, results, profile."""
import sqlite3
from datetime import date

from flask import Blueprint, flash, redirect, render_template, request, url_for

from ..errors import ConflictError, DomainError
from ..repositories import bookings as bookings_repo
from ..repositories import catalog as catalog_repo
from ..repositories import evaluations as evaluations_repo
from ..repositories import slots as slots_repo
from ..repositories import users as users_repo
from ..security import current_user, role_required
from ..services import audit_service, validation
from . import db, flash_error, services

bp = Blueprint("student", __name__, url_prefix="/student")
student_only = role_required("Student")


@bp.route("/dashboard")
@student_only
def dashboard():
    user = current_user()
    today = date.today().isoformat()
    with db().read() as con:
        my_bookings = bookings_repo.list_bookings_for_student(con, user["student_id"])
        results = evaluations_repo.list_results_for_student(con, user["student_id"])
    upcoming = [b for b in my_bookings
                if b["status"] in ("Booked", "Waitlisted") and b["exam_date"] >= today]
    stats = {
        "upcoming_bookings": sum(1 for b in upcoming if b["status"] == "Booked"),
        "waitlisted": sum(1 for b in upcoming if b["status"] == "Waitlisted"),
        "results_count": len(results),
    }
    return render_template("student/dashboard.html", stats=stats, upcoming=upcoming)


@bp.route("/examinations")
@student_only
def examinations():
    with db().read() as con:
        exam_list = catalog_repo.list_examinations_for_student(con)
    return render_template("student/examinations.html", examinations=exam_list)


@bp.route("/examinations/<int:exam_id>/slots")
@student_only
def exam_slots(exam_id):
    user = current_user()
    with db().read() as con:
        exam = catalog_repo.get_examination(con, exam_id)
        if exam is None:
            flash("Examination not found.", "error")
            return redirect(url_for("student.examinations"))
        slot_list = slots_repo.list_slots(con, exam_id=exam_id, upcoming_only=True)
        my_active = bookings_repo.get_active_booking_for_exam(
            con, user["student_id"], exam_id)
    for slot in slot_list:
        slot["my_status"] = (
            my_active["status"]
            if my_active and my_active["slot_id"] == slot["slot_id"] else None)
    return render_template("student/exam_slots.html", exam=exam, slots=slot_list)


@bp.route("/slots/<int:slot_id>/book", methods=["POST"])
@student_only
def book_slot(slot_id):
    try:
        booking = services()["booking"].book_slot(current_user(), slot_id)
        if booking["status"] == "Booked":
            flash("Seat booked. See My Bookings for details.", "success")
        else:
            flash(f"Slot is full — you are waitlist position "
                  f"{booking['waitlist_position']}. We will notify you if a seat opens.",
                  "info")
        return redirect(url_for("student.bookings"))
    except DomainError as exc:
        flash_error(exc)
        return redirect(url_for("student.examinations"))


@bp.route("/bookings")
@student_only
def bookings():
    user = current_user()
    with db().read() as con:
        booking_list = bookings_repo.list_bookings_for_student(con, user["student_id"])
    return render_template("student/bookings.html", bookings=booking_list)


@bp.route("/bookings/<int:booking_id>/cancel", methods=["POST"])
@student_only
def cancel_booking(booking_id):
    try:
        services()["booking"].cancel_booking(current_user(), booking_id)
        flash("Booking cancelled. If someone was waitlisted, they have been promoted.",
              "success")
    except DomainError as exc:
        flash_error(exc)
    return redirect(url_for("student.bookings"))


@bp.route("/results")
@student_only
def results():
    user = current_user()
    with db().read() as con:
        result_list = evaluations_repo.list_results_for_student(con, user["student_id"])
    return render_template("student/results.html", results=result_list)


@bp.route("/profile", methods=["GET", "POST"])
@student_only
def profile():
    user = current_user()
    if request.method == "POST":
        try:
            name = validation.require_text(request.form.get("name", ""), "Name", 100)
            email = validation.validate_email(request.form.get("email", ""))
            department = validation.require_text(
                request.form.get("department", ""), "Department", 80)
            with db().write() as con:
                users_repo.update_student_profile(
                    con, user["student_id"], name, email, department)
                audit_service.record(
                    con, user, "profile.updated", "user", user["user_id"],
                    f"{name} updated their profile.")
            flash("Profile updated.", "success")
            return redirect(url_for("student.profile"))
        except sqlite3.IntegrityError:
            flash_error(ConflictError("That email is already used by another account."))
        except DomainError as exc:
            flash_error(exc)
    with db().read() as con:
        student = users_repo.get_student(con, user["student_id"])
    return render_template(
        "student/profile.html",
        profile={
            "name": student["name"], "email": student["email"],
            "department": student["department"], "username": student["username"],
        })
