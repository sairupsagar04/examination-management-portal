"""Application factory.

Wires config, database, services and blueprints together. Tests create
isolated app instances with a temporary DATABASE_PATH; production uses the
same factory behind gunicorn (see Dockerfile).
"""
import click
from flask import Flask, jsonify, render_template, request

from .config import Config
from .db import Database
from .errors import DomainError
from .repositories import notifications as notif_repo
from .security import csrf_token, current_user, validate_csrf
from .services.analytics_service import AnalyticsService
from .services.auth_service import AuthService
from .services.booking_service import BookingService
from .services.catalog_service import CatalogService
from .services.evaluation_service import EvaluationService
from .services.notification_service import dispatch_outbox
from .services.scheduler_service import SchedulerService
from .services.slot_service import SlotService


def create_app(config_object=Config, overrides: dict | None = None) -> Flask:
    app = Flask(__name__)
    app.config.from_object(config_object)
    if overrides:
        app.config.update(overrides)

    database = Database(app.config["DATABASE_PATH"])
    database.init_schema()
    app.extensions["db"] = database
    app.extensions["services"] = {
        "auth": AuthService(database),
        "catalog": CatalogService(database),
        "slots": SlotService(database),
        "booking": BookingService(database),
        "evaluation": EvaluationService(database),
        "analytics": AnalyticsService(database),
        "scheduler": SchedulerService(database),
    }

    from .blueprints import admin, api, auth, examiner, student

    app.register_blueprint(auth.bp)
    app.register_blueprint(admin.bp)
    app.register_blueprint(examiner.bp)
    app.register_blueprint(student.bp)
    app.register_blueprint(api.bp)

    app.before_request(validate_csrf)
    app.jinja_env.globals["csrf_token"] = csrf_token

    @app.context_processor
    def inject_globals():
        user = current_user()
        unread = 0
        if user is not None:
            with database.read() as con:
                unread = notif_repo.unread_count(con, user["user_id"])
        return {"current_user": user, "unread_notifications": unread}

    # ------------------------------------------------------------ errors --
    @app.errorhandler(DomainError)
    def handle_domain_error(exc: DomainError):
        if request.path.startswith("/api/"):
            return jsonify({"error": {"code": exc.code, "message": exc.message}}), exc.status
        return render_template("shared/error.html", code=exc.status,
                               message=exc.message), exc.status

    @app.errorhandler(404)
    def handle_404(exc):
        if request.path.startswith("/api/"):
            return jsonify({"error": {"code": "not_found",
                                      "message": "Resource not found."}}), 404
        return render_template("shared/error.html", code=404,
                               message="The page you requested does not exist."), 404

    @app.errorhandler(403)
    def handle_403(exc):
        return render_template("shared/error.html", code=403,
                               message="You do not have permission to view this page."), 403

    @app.errorhandler(400)
    def handle_400(exc):
        message = getattr(exc, "description", "Bad request.")
        if request.path.startswith("/api/"):
            return jsonify({"error": {"code": "bad_request", "message": message}}), 400
        return render_template("shared/error.html", code=400, message=message), 400

    # --------------------------------------------------------------- CLI --
    @app.cli.command("init-db")
    def init_db_command():
        """Create the database schema (idempotent)."""
        database.init_schema()
        click.echo(f"Schema ready at {database.path}")

    @app.cli.command("seed-demo")
    def seed_demo_command():
        """Load realistic demo data (safe to re-run; skips if already seeded)."""
        from scripts.seed_demo import seed

        result = seed(database)
        click.echo(result)

    @app.cli.command("send-outbox")
    def send_outbox_command():
        """Deliver queued email via SMTP if configured."""
        report = dispatch_outbox(database, app.config)
        click.echo(f"Outbox: {report}")

    return app
