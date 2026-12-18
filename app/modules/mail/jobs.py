"""Scheduled jobs of the mail module."""

from __future__ import annotations

from sqlalchemy.orm import Session

from app.core.jobs import ScheduledJob, session_job
from app.modules.mail import retention
from app.modules.mail.settings import mail_env
from app.modules.mail.sync import cleanup, run_sync


def _sync(session: Session) -> None:
    run_sync(session)


def _cleanup(session: Session) -> None:
    cleanup(session)


def _retention(session: Session) -> None:
    retention.run(session)


JOBS = [
    ScheduledJob(
        "mail.sync",
        session_job(_sync),
        {"minute": f"*/{mail_env().sync_minutes}"},
        description="Sync mailboxes (IMAP), write back flags and moves, send queued mail",
        misfire_grace_time=300,
        min_interval_seconds=60,
    ),
    ScheduledJob(
        "mail.cleanup",
        session_job(_cleanup),
        {"hour": 3, "minute": 40},
        description="Drop cached bodies and attachments of old messages (SCM_MAIL_CACHE_DAYS)",
    ),
    ScheduledJob(
        "mail.retention",
        session_job(_retention),
        {"hour": 3, "minute": 50},
        description="Remove letters older than the club's mail retention from the program "
        "(never from the mail server)",
    ),
]
