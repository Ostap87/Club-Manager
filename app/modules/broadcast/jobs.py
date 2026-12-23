"""The background job (see ``app.core.jobs``)."""

from __future__ import annotations

from app.core.db import get_db
from app.core.jobs import ScheduledJob
from app.modules.broadcast import engine


def run_job() -> None:
    with get_db().session() as session:
        engine.run(session)


JOBS = [
    ScheduledJob(
        "broadcast.run",
        run_job,
        {"minute": "*"},
        "Start scheduled broadcasts, follow their deliveries and try the next channel",
        misfire_grace_time=300,
        min_interval_seconds=20,
    )
]
