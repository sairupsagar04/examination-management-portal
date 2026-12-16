"""Application configuration.

Secrets come from environment variables. The development fallbacks exist so a
student can run the project with zero setup, but they print a loud warning and
must never be used in a real deployment.
"""
import os
import secrets
import warnings


class Config:
    # Session signing key. In production set SECRET_KEY in the environment.
    SECRET_KEY = os.environ.get("SECRET_KEY")
    if not SECRET_KEY:
        SECRET_KEY = "dev-only-insecure-key-change-me"
        warnings.warn(
            "SECRET_KEY environment variable is not set; using an insecure "
            "development fallback. Set SECRET_KEY before deploying.",
            stacklevel=2,
        )

    # JWT signing key for the REST API; falls back to SECRET_KEY.
    JWT_SECRET = os.environ.get("JWT_SECRET", SECRET_KEY)
    JWT_EXPIRY_SECONDS = int(os.environ.get("JWT_EXPIRY_SECONDS", "3600"))

    # SQLite database file. Overridable for tests / Docker volume.
    DATABASE_PATH = os.environ.get(
        "DATABASE_PATH",
        os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
                     "instance", "examination.db"),
    )

    # Session cookie hardening.
    SESSION_COOKIE_HTTPONLY = True
    SESSION_COOKIE_SAMESITE = "Lax"
    # SESSION_COOKIE_SECURE should be True behind HTTPS in production.
    SESSION_COOKIE_SECURE = os.environ.get("SESSION_COOKIE_SECURE", "0") == "1"
    PERMANENT_SESSION_LIFETIME = 60 * 60 * 8  # 8 hours

    # Optional SMTP for real email delivery. If unset, mail is queued in the
    # email_outbox table and logged instead of sent (never blocks a request).
    SMTP_HOST = os.environ.get("SMTP_HOST")
    SMTP_PORT = int(os.environ.get("SMTP_PORT", "587"))
    SMTP_USERNAME = os.environ.get("SMTP_USERNAME")
    SMTP_PASSWORD = os.environ.get("SMTP_PASSWORD")
    SMTP_FROM = os.environ.get("SMTP_FROM", "portal@example.edu")
    SMTP_USE_TLS = os.environ.get("SMTP_USE_TLS", "1") == "1"


def generate_secret_key() -> str:
    """Helper for operators: python -c "from app.config import generate_secret_key; print(generate_secret_key())" """
    return secrets.token_hex(32)
