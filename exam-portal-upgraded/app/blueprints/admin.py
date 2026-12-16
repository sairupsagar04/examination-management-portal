"""Admin pages: approvals, catalog, oversight, analytics, scheduler."""
import math
from datetime import date, timedelta

from flask import Blueprint, flash, redirect, render_template, request, url_for

from ..errors import DomainError
from ..repositories import audit as audit_repo
from ..repositories import bookings as bookings_repo
from ..repositories import catalog as catalog_repo
from ..repositories import slots as slots_repo
from ..repositories import users as users_repo
from ..security import current_user, role_required
from . import db, flash_error, services

bp = Blueprint("admin", __name__, url_prefix="/admin")
admin_only = role_required("Admin")


@bp.route("/dashboard")
@admin_only
def dashboard():
    with db().read() as con:
        recent_audit = audit_repo.recent_audit(con, limit=8)
    return render_template(
        "admin/dashboard.html",
        stats=services()["analytics"].admin_dashboard_stats(),
        recent_audit=recent_audit,
    )


# --------------------------------------------------------------- approvals --
@bp.route("/approvals")
@admin_only
def approvals():
    with db().read() as con:
        pending = users_repo.list_pending_users(con)
    return render_template("admin/approvals.html", pending_users=pending)


@bp.route("/approvals/<int:user_id>/approve", methods=["POST"])
@admin_only
def approve_user(user_id):
    try:
        services()["auth"].approve_user(current_user(), user_id)
        flash("User approved. They can now log in.", "success")
    except DomainError as exc:
        flash_error(exc)
    return redirect(url_for("admin.approvals"))


@bp.route("/approvals/<int:user_id>/reject", methods=["POST"])
@admin_only
def reject_user(user_id):
    try:
        services()["auth"].reject_user(current_user(), user_id)
        flash("Registration rejected.", "info")
    except DomainError as exc:
        flash_error(exc)
    return redirect(url_for("admin.approvals"))


# ----------------------------------------------------------------- courses --
@bp.route("/courses", methods=["GET", "POST"])
@admin_only
def courses():
    if request.method == "POST":
        try:
            services()["catalog"].create_course(
                current_user(),
                request.form.get("course_code", ""),
                request.form.get("course_name", ""),
                request.form.get("department", ""),
                request.form.get("description", ""),
            )
            flash("Course created.", "success")
            return redirect(url_for("admin.courses"))
        except DomainError as exc:
            flash_error(exc)
    with db().read() as con:
        course_list = catalog_repo.list_courses(con)
    return render_template("admin/courses.html", courses=course_list)


@bp.route("/courses/<int:course_id>/delete", methods=["POST"])
@admin_only
def delete_course(course_id):
    try:
        services()["catalog"].delete_course(current_user(), course_id)
        flash("Course deleted.", "success")
    except DomainError as exc:
        flash_error(exc)
    return redirect(url_for("admin.courses"))


# ------------------------------------------------------------- examinations --
@bp.route("/examinations", methods=["GET", "POST"])
@admin_only
def examinations():
    if request.method == "POST":
        try:
            services()["catalog"].create_examination(
                current_user(),
                request.form.get("course_id", type=int),
                request.form.get("exam_name", ""),
                request.form.get("exam_type", ""),
                request.form.get("description", ""),
            )
            flash("Examination created. Add rubric criteria next.", "success")
            return redirect(url_for("admin.examinations"))
        except DomainError as exc:
            flash_error(exc)
    with db().read() as con:
        exam_list = catalog_repo.list_examinations(con)
        course_list = catalog_repo.list_courses(con)
    return render_template(
        "admin/examinations.html", examinations=exam_list, courses=course_list)


@bp.route("/examinations/<int:exam_id>/delete", methods=["POST"])
@admin_only
def delete_examination(exam_id):
    try:
        services()["catalog"].delete_examination(current_user(), exam_id)
        flash("Examination deleted.", "success")
    except DomainError as exc:
        flash_error(exc)
    return redirect(url_for("admin.examinations"))


@bp.route("/examinations/<int:exam_id>/rubrics", methods=["GET", "POST"])
@admin_only
def rubrics(exam_id):
    if request.method == "POST":
        try:
            services()["catalog"].create_rubric(
                current_user(), exam_id,
                request.form.get("criterion_name", ""),
                request.form.get("maximum_marks", ""),
                request.form.get("weightage", ""),
                request.form.get("description", ""),
            )
            flash("Rubric criterion added.", "success")
            return redirect(url_for("admin.rubrics", exam_id=exam_id))
        except DomainError as exc:
            flash_error(exc)
    with db().read() as con:
        exam = catalog_repo.get_examination(con, exam_id)
        rubric_list = catalog_repo.list_rubrics(con, exam_id)
    if exam is None:
        flash("Examination not found.", "error")
        return redirect(url_for("admin.examinations"))
    return render_template(
        "admin/rubrics.html", exam=exam, rubrics=rubric_list,
        total_weight=sum(r["weightage"] for r in rubric_list))


@bp.route("/rubrics/<int:rubric_id>/delete", methods=["POST"])
@admin_only
def delete_rubric(rubric_id):
    with db().read() as con:
        rubric = catalog_repo.get_rubric(con, rubric_id)
    try:
        services()["catalog"].delete_rubric(current_user(), rubric_id)
        flash("Rubric criterion deleted.", "success")
    except DomainError as exc:
        flash_error(exc)
    if rubric:
        return redirect(url_for("admin.rubrics", exam_id=rubric["exam_id"]))
    return redirect(url_for("admin.examinations"))


# -------------------------------------------------------------- assignments --
@bp.route("/assignments", methods=["GET", "POST"])
@admin_only
def assignments():
    if request.method == "POST":
        try:
            services()["catalog"].create_assignment(
                current_user(),
                request.form.get("examiner_id", type=int),
                request.form.get("exam_id", type=int),
            )
            flash("Examiner assigned.", "success")
            return redirect(url_for("admin.assignments"))
        except DomainError as exc:
            flash_error(exc)
    with db().read() as con:
        assignment_list = catalog_repo.list_assignments(con)
        examiner_list = users_repo.list_examiners(con)
        exam_list = catalog_repo.list_examinations(con, active_only=True)
    return render_template(
        "admin/assignments.html", assignments=assignment_list,
        examiners=examiner_list, examinations=exam_list)


@bp.route("/assignments/<int:assignment_id>/delete", methods=["POST"])
@admin_only
def delete_assignment(assignment_id):
    try:
        services()["catalog"].delete_assignment(current_user(), assignment_id)
        flash("Assignment removed.", "success")
    except DomainError as exc:
        flash_error(exc)
    return redirect(url_for("admin.assignments"))


# -------------------------------------------------------------------- slots --
@bp.route("/slots")
@admin_only
def slots():
    with db().read() as con:
        slot_list = slots_repo.list_slots(con)
    return render_template("admin/slots.html", slots=slot_list)


@bp.route("/slots/<int:slot_id>/close", methods=["POST"])
@admin_only
def close_slot(slot_id):
    try:
        services()["slots"].close_slot(current_user(), slot_id)
        flash("Slot closed; affected students were notified.", "success")
    except DomainError as exc:
        flash_error(exc)
    return redirect(url_for("admin.slots"))


# ----------------------------------------------------------------- bookings --
@bp.route("/bookings")
@admin_only
def bookings():
    status = request.args.get("status", "")
    query = request.args.get("q", "").strip()
    with db().read() as con:
        booking_list = bookings_repo.list_all_bookings(
            con, status=status or None, query=query or None)
    return render_template(
        "admin/bookings.html", bookings=booking_list,
        filters={"status": status, "q": query})


# ---------------------------------------------------------------- audit log --
@bp.route("/audit-log")
@admin_only
def audit_log():
    page = max(request.args.get("page", 1, type=int), 1)
    per_page = 25
    filters = {
        "action": request.args.get("action", ""),
        "entity_type": request.args.get("entity_type", ""),
        "q": request.args.get("q", "").strip(),
    }
    with db().read() as con:
        total = audit_repo.count_audit(
            con, action=filters["action"] or None,
            entity_type=filters["entity_type"] or None,
            query=filters["q"] or None)
        entries = audit_repo.list_audit(
            con, action=filters["action"] or None,
            entity_type=filters["entity_type"] or None,
            query=filters["q"] or None,
            limit=per_page, offset=(page - 1) * per_page)
        actions = audit_repo.distinct_actions(con)
        entity_types = audit_repo.distinct_entity_types(con)
    return render_template(
        "admin/audit_log.html", entries=entries, filters=filters,
        actions=actions, entity_types=entity_types,
        page=page, total_pages=max(math.ceil(total / per_page), 1))


# ------------------------------------------------------- analytics/moderation --
@bp.route("/analytics")
@admin_only
def analytics():
    return render_template("admin/analytics.html", **services()["analytics"].analytics_page())


@bp.route("/moderation")
@admin_only
def moderation():
    return render_template(
        "admin/moderation.html", **services()["analytics"].moderation_report())


# ---------------------------------------------------------------- scheduler --
@bp.route("/scheduler", methods=["GET", "POST"])
@admin_only
def scheduler():
    if request.method == "POST":
        try:
            proposal_id = services()["scheduler"].generate_proposal(
                current_user(),
                start_date=request.form.get("start_date", ""),
                num_days=request.form.get("num_days", ""),
                day_start=request.form.get("day_start", ""),
                day_end=request.form.get("day_end", ""),
                rooms=request.form.get("rooms", ""),
                department_rule=request.form.get("department_rule", "any"),
                sessions_per_exam=request.form.get("sessions_per_exam", ""),
                duration_minutes=request.form.get("duration_minutes", ""),
                capacity_per_session=request.form.get("capacity_per_session", ""),
            )
            return redirect(url_for("admin.scheduler_preview", proposal_id=proposal_id))
        except DomainError as exc:
            flash_error(exc)
    with db().read() as con:
        exam_list = catalog_repo.list_examinations(con, active_only=True)
        examiner_list = users_repo.list_examiners(con)
        default_rule = catalog_repo.get_setting(con, "department_rule", "any")
    defaults = {
        "start_date": (date.today() + timedelta(days=7)).isoformat(),
        "num_days": 5, "day_start": "09:00", "day_end": "17:00",
        "rooms": "A101, A102, B201",
        "department_rule": default_rule,
        "sessions_per_exam": 2, "duration_minutes": 60,
        "capacity_per_session": 30,
    }
    for exam in exam_list:
        exam["sessions_needed_default"] = defaults["sessions_per_exam"]
    return render_template(
        "admin/scheduler.html", examinations=exam_list,
        examiners=examiner_list, defaults=defaults)


@bp.route("/scheduler/proposals/<int:proposal_id>")
@admin_only
def scheduler_preview(proposal_id):
    try:
        proposal = services()["scheduler"].get_proposal(proposal_id)
    except DomainError as exc:
        flash_error(exc)
        return redirect(url_for("admin.scheduler"))
    payload = proposal["payload"]
    return render_template(
        "admin/scheduler_preview.html",
        proposal=proposal,
        sessions=payload["sessions"],
        unscheduled=payload["unscheduled"],
        report=payload["report"],
        examiner_loads=payload["examiner_loads"],
    )


@bp.route("/scheduler/proposals/<int:proposal_id>/accept", methods=["POST"])
@admin_only
def scheduler_accept(proposal_id):
    try:
        created = services()["scheduler"].accept_proposal(current_user(), proposal_id)
        flash(f"Schedule accepted: {created} slot(s) created.", "success")
        return redirect(url_for("admin.slots"))
    except DomainError as exc:
        flash_error(exc)
        return redirect(url_for("admin.scheduler_preview", proposal_id=proposal_id))


@bp.route("/scheduler/proposals/<int:proposal_id>/discard", methods=["POST"])
@admin_only
def scheduler_discard(proposal_id):
    try:
        services()["scheduler"].discard_proposal(current_user(), proposal_id)
        flash("Proposal discarded; no slots were created.", "info")
    except DomainError as exc:
        flash_error(exc)
    return redirect(url_for("admin.scheduler"))


# ----------------------------------------------------------------- settings --
@bp.route("/settings", methods=["GET", "POST"])
@admin_only
def settings():
    if request.method == "POST":
        try:
            services()["catalog"].update_settings(
                current_user(),
                request.form.get("department_rule", "any"),
                request.form.get("booking_open", "1") == "1",
            )
            flash("Settings saved.", "success")
            return redirect(url_for("admin.settings"))
        except DomainError as exc:
            flash_error(exc)
    with db().read() as con:
        current = catalog_repo.all_settings(con)
    return render_template(
        "admin/settings.html",
        settings={
            "department_rule": current.get("department_rule", "any"),
            "booking_open": current.get("booking_open", "1"),
        })
