"""Authentication pages, role home redirect, notifications inbox."""
from flask import Blueprint, flash, redirect, render_template, request, url_for

from ..errors import DomainError
from ..repositories import notifications as notif_repo
from ..security import current_user, login_required, login_user, logout_user
from . import db, flash_error, services

bp = Blueprint("auth", __name__)

ROLE_HOME = {
    "Admin": "admin.dashboard",
    "Examiner": "examiner.dashboard",
    "Student": "student.dashboard",
}


@bp.route("/")
def index():
    user = current_user()
    if user is None:
        return redirect(url_for("auth.login"))
    return redirect(url_for(ROLE_HOME[user["role"]]))


@bp.route("/login", methods=["GET", "POST"])
def login():
    if current_user() is not None:
        return redirect(url_for("auth.index"))
    if request.method == "POST":
        try:
            user = services()["auth"].authenticate(
                request.form.get("username", ""), request.form.get("password", ""))
        except DomainError as exc:
            flash_error(exc)
            return render_template("auth/login.html"), 401
        login_user(user)
        flash(f"Welcome back, {user['display_name']}.", "success")
        next_url = request.args.get("next", "")
        # Only honour local paths to avoid open-redirect abuse.
        if next_url.startswith("/") and not next_url.startswith("//"):
            return redirect(next_url)
        return redirect(url_for(ROLE_HOME[user["role"]]))
    return render_template("auth/login.html")


@bp.route("/register", methods=["GET", "POST"])
def register():
    if request.method == "POST":
        try:
            services()["auth"].register(
                name=request.form.get("name", ""),
                username=request.form.get("username", ""),
                email=request.form.get("email", ""),
                password=request.form.get("password", ""),
                department=request.form.get("department", ""),
                role=request.form.get("role", ""),
            )
        except DomainError as exc:
            flash_error(exc)
            return render_template("auth/register.html"), exc.status
        flash("Registration successful. An admin must approve your account "
              "before you can log in.", "success")
        return redirect(url_for("auth.login"))
    return render_template("auth/register.html")


@bp.route("/logout", methods=["POST"])
@login_required
def logout():
    logout_user()
    flash("You have been logged out.", "info")
    return redirect(url_for("auth.login"))


@bp.route("/notifications")
@login_required
def notifications():
    user = current_user()
    with db().read() as con:
        items = notif_repo.list_notifications(con, user["user_id"])
    return render_template("auth/notifications.html", notifications=items)


@bp.route("/notifications/<int:notification_id>/read", methods=["POST"])
@login_required
def mark_notification_read(notification_id):
    user = current_user()
    with db().write() as con:
        notif_repo.mark_read(con, notification_id, user["user_id"])
    return redirect(url_for("auth.notifications"))


@bp.route("/notifications/read-all", methods=["POST"])
@login_required
def mark_all_notifications_read():
    user = current_user()
    with db().write() as con:
        notif_repo.mark_all_read(con, user["user_id"])
    return redirect(url_for("auth.notifications"))
