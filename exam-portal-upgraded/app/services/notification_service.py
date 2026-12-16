"""Notifications: in-app inbox + queued email.

`notify` runs inside the caller's transaction: the in-app notification and
the email-outbox row commit together with the business change that caused
them. Actual SMTP delivery happens later via `dispatch_outbox` (CLI command
`flask send-outbox`), so a slow or missing mail server can never block or
break a booking request. If SMTP is not configured, mail simply stays queued
and is logged — the in-app inbox remains the source of truth.
"""
import logging
import smtplib
from email.message import EmailMessage

from ..repositories import notifications as notif_repo

log = logging.getLogger(__name__)


def notify(con, user_id, title, body="", email=None):
    """Create an in-app notification and queue an email copy."""
    if user_id is None:
        return
    notif_repo.create_notification(con, user_id, title, body)
    if email:
        notif_repo.enqueue_email(con, email, f"[Examination Portal] {title}", body or title)


def dispatch_outbox(db, config, limit=50) -> dict:
    """Send queued mail via SMTP if configured. Returns a small report dict."""
    with db.read() as con:
        queued = notif_repo.queued_emails(con, limit=limit)

    if not queued:
        return {"queued": 0, "sent": 0, "failed": 0, "smtp_configured": bool(config.SMTP_HOST)}

    if not config.SMTP_HOST:
        log.info("SMTP not configured; %d email(s) remain queued in outbox.", len(queued))
        return {"queued": len(queued), "sent": 0, "failed": 0, "smtp_configured": False}

    sent = failed = 0
    try:
        with smtplib.SMTP(config.SMTP_HOST, config.SMTP_PORT, timeout=15) as server:
            if config.SMTP_USE_TLS:
                server.starttls()
            if config.SMTP_USERNAME:
                server.login(config.SMTP_USERNAME, config.SMTP_PASSWORD or "")
            for mail in queued:
                message = EmailMessage()
                message["From"] = config.SMTP_FROM
                message["To"] = mail["to_email"]
                message["Subject"] = mail["subject"]
                message.set_content(mail["body"])
                try:
                    server.send_message(message)
                    status = "Sent"
                    sent += 1
                except Exception:  # per-message failure: mark and continue
                    log.exception("Failed to send outbox email %s", mail["outbox_id"])
                    status = "Failed"
                    failed += 1
                with db.write() as con:
                    notif_repo.mark_email(con, mail["outbox_id"], status)
    except Exception:
        log.exception("SMTP connection failed; mail remains queued.")
        return {"queued": len(queued), "sent": sent, "failed": failed, "smtp_configured": True}

    return {"queued": len(queued), "sent": sent, "failed": failed, "smtp_configured": True}
