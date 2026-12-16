"""Examiner pages: own slots, bookings to evaluate, rubric evaluation."""
from flask import Blueprint, flash, redirect, render_template, request, url_for

from ..errors import DomainError
from ..repositories import bookings as bookings_repo
from ..repositories import catalog as catalog_repo
from ..repositories import evaluations as evaluations_repo
from ..repositories import slots as slots_repo
from ..security import current_user, role_required
from . import db, flash_error, services

bp = Blueprint("examiner", __name__, url_prefix="/examiner")
examiner_only = role_required("Examiner")


@bp.route("/dashboard")
@examiner_only
def dashboard():
    user = current_user()
    with db().read() as con:
        upcoming = [s for s in slots_repo.list_slots(
            con, examiner_id=user["examiner_id"], upcoming_only=True)
            if s["status"] != "Closed"]
        stats = {
            "upcoming_slots": len(upcoming),
            "total_bookings": sum(s["booked_count"] for s in upcoming),
            "pending_evaluations": evaluations_repo.pending_evaluations_for_examiner(
                con, user["examiner_id"]),
            "completed_evaluations": evaluations_repo.count_evaluations_for_examiner(
                con, user["examiner_id"]),
        }
    return render_template("examiner/dashboard.html", stats=stats, upcoming=upcoming[:8])


@bp.route("/slots", methods=["GET", "POST"])
@examiner_only
def slots():
    user = current_user()
    if request.method == "POST":
        try:
            services()["slots"].create_slot(
                user,
                exam_id=request.form.get("exam_id", type=int),
                room=request.form.get("room", ""),
                exam_date=request.form.get("exam_date", ""),
                start_time=request.form.get("start_time", ""),
                end_time=request.form.get("end_time", ""),
                max_capacity=request.form.get("max_capacity", ""),
            )
            flash("Slot created. Students can now book it.", "success")
            return redirect(url_for("examiner.slots"))
        except DomainError as exc:
            flash_error(exc)
    with db().read() as con:
        slot_list = slots_repo.list_slots(con, examiner_id=user["examiner_id"])
        assigned = catalog_repo.list_assigned_exams(con, user["examiner_id"])
    return render_template(
        "examiner/slots.html", slots=slot_list, assigned_exams=assigned)


@bp.route("/slots/<int:slot_id>/cancel", methods=["POST"])
@examiner_only
def cancel_slot(slot_id):
    try:
        services()["slots"].close_slot(current_user(), slot_id)
        flash("Slot cancelled; booked students were notified.", "success")
    except DomainError as exc:
        flash_error(exc)
    return redirect(url_for("examiner.slots"))


@bp.route("/bookings")
@examiner_only
def bookings():
    user = current_user()
    with db().read() as con:
        booking_list = bookings_repo.list_bookings_for_examiner(con, user["examiner_id"])
    return render_template("examiner/bookings.html", bookings=booking_list)


@bp.route("/evaluate/<int:booking_id>", methods=["GET", "POST"])
@examiner_only
def evaluate(booking_id):
    user = current_user()
    if request.method == "POST":
        # Form fields are score_<rubric_id>, one per criterion.
        scores = {}
        for key, value in request.form.items():
            if key.startswith("score_"):
                try:
                    scores[int(key[len("score_"):])] = value
                except ValueError:
                    continue
        try:
            services()["evaluation"].evaluate_booking(
                user, booking_id, scores, remarks=request.form.get("remarks", ""))
            flash("Evaluation recorded and result published to the student.", "success")
            return redirect(url_for("examiner.bookings"))
        except DomainError as exc:
            flash_error(exc)
    try:
        booking, rubrics = services()["evaluation"].get_evaluation_form(user, booking_id)
    except DomainError as exc:
        flash_error(exc)
        return redirect(url_for("examiner.bookings"))
    return render_template("examiner/evaluate.html", booking=booking, rubrics=rubrics)
