"""Scheduled jobs of the cloud module."""

from __future__ import annotations

from sqlalchemy.orm import Session

from app.core.jobs import ScheduledJob, session_job
from app.modules.cloud.sync import run_sync, run_verify


def _sync(session: Session) -> None:
    run_sync(session)


def _verify(session: Session) -> None:
    run_verify(session)


JOBS = [
    ScheduledJob(
        "cloud.sync",
        session_job(_sync),
        {"minute": "*/3"},
        description="Upload queued files and backups to the cloud, restore, mirror deletions",
        misfire_grace_time=300,
        min_interval_seconds=60,
    ),
    ScheduledJob(
        "cloud.verify",
        session_job(_verify),
        {"hour": 4, "minute": 31},  # not in a minute of cloud.sync
        description="Check cloud copies still exist; queue files of automatic areas",
    ),
]
