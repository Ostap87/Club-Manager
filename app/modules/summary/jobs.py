"""Scheduled job of the monthly summary: the letter of the 1st of the month."""

from __future__ import annotations

from sqlalchemy.orm import Session

from app.core.jobs import ScheduledJob, session_job
from app.core.storage import storage_settings
from app.modules.summary.delivery import monthly_job


def _send(session: Session) -> None:
    monthly_job(session, storage_settings())


JOBS = [
    ScheduledJob(
        "summary.monthly",
        session_job(_send),
        # Every quarter of an hour: each club is sent its letter from 08:00 of the 1st by
        # its own time zone, once.
        {"minute": "*/15"},
        description="Send the monthly summary of the previous month on the 1st",
    )
]
