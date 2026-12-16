"""Web + API blueprints. Routes stay thin: parse input, call a service, render."""
from flask import current_app, flash

from ..errors import DomainError


def services():
    """The service registry built by the app factory."""
    return current_app.extensions["services"]


def db():
    return current_app.extensions["db"]


def flash_error(exc: DomainError):
    flash(exc.message, "error")
