"""Scheduled job of the Telegram hub."""

from __future__ import annotations

from sqlalchemy.orm import Session

from app.core.jobs import ScheduledJob, session_job
from app.modules.telegram_hub import worker


def _send(session: Session) -> None:
    worker.job(session)


JOBS = [
    ScheduledJob(
        "telegram_hub.send",
        session_job(_send),
        {"minute": "*"},
        description=(
            "Telegram: scheduled and queued posts, replies, broadcasts, chat checks, "
            "downloads of incoming files"
        ),
        misfire_grace_time=60,
        min_interval_seconds=30,
    ),
]
