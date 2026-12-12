"""Scheduled job of the storage monitor."""

from __future__ import annotations

from sqlalchemy.orm import Session

from app.core.jobs import ScheduledJob, session_job
from app.core.storage import storage_settings
from app.modules.storage_monitor.service import daily_check


def _check(session: Session) -> None:
    daily_check(session, storage_settings())


JOBS = [
    ScheduledJob(
        "storage_monitor.check",
        session_job(_check),
        {"hour": 7, "minute": 10},
        description="Notify admins once a day while disk or cloud space is low",
    )
]
