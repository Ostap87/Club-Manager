"""Generic scheduled jobs contributed by modules.

Core's own jobs come from :func:`core_jobs`. A module registers jobs under the
``scheduler.job`` extension point::

    extensions={JOB_EXTENSION_POINT: [ScheduledJob("medical.daily_check", run, {"hour": 6})]}

:func:`start_job_scheduler` (called from the app lifespan) runs every job of every
installed module in one APScheduler ``BackgroundScheduler`` in the club timezone. It is
off in tests (``env == "test"``). Jobs can also be run by hand or from cron with
``python -m app.cli jobs run <id>``.

Several uvicorn workers each start a scheduler, so every run takes a per-job file lock in
``data/jobs/`` (no overlap) and records when it started: a run that another worker began
less than ``min_interval_seconds`` ago is skipped, so the same tick never runs twice.
A lock or a start marker dated later than now was written while the computer's clock was
ahead: it is not believed (the lock is stale, the marker absent), or the job would stand
still until that moment comes. The log says so once, at WARNING.
Exceptions are logged with the job id and exception type only (messages may carry
personal data) and never stop the scheduler.
"""

from __future__ import annotations

import contextlib
import logging
import os
import re
import time
from collections.abc import Callable, Iterator
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

from apscheduler.schedulers.background import BackgroundScheduler
from apscheduler.triggers.cron import CronTrigger
from sqlalchemy.orm import Session

from app.core.config import Settings
from app.core.db import get_db
from app.core.modules.registry import ModuleRegistry

log = logging.getLogger("scm.jobs")

JOB_EXTENSION_POINT = "scheduler.job"
JOBS_DIR_NAME = "jobs"
LOCK_STALE_SECONDS = 2 * 3600
# Two readings of one clock may differ by a moment (the file system's time and the
# program's); more than this ahead of now is a clock that was ahead.
CLOCK_SLACK_SECONDS = 60
_ID_RE = re.compile(r"^[a-z0-9_.-]{1,80}$")


@dataclass(frozen=True)
class ScheduledJob:
    """A function run on a cron schedule.

    ``cron`` holds :class:`~apscheduler.triggers.cron.CronTrigger` keyword arguments,
    e.g. ``{"hour": 6, "minute": 5}`` or ``{"minute": "*/5"}``.
    """

    id: str
    func: Callable[[], None]
    cron: dict[str, Any] = field(default_factory=lambda: {"hour": 6, "minute": 0})
    description: str = ""
    misfire_grace_time: int = 3600
    # Skip a run when another worker started this job less than this many seconds ago.
    min_interval_seconds: int = 60

    def __post_init__(self) -> None:
        if not _ID_RE.match(self.id):
            raise ValueError(f"Invalid job id {self.id!r}")


def session_job(fn: Callable[[Session], object]) -> Callable[[], None]:
    """Adapt ``fn(session)`` (e.g. a module's ``daily_check``) to a job: a new database
    session per run, closed afterwards. ``fn`` commits itself."""

    def run() -> None:
        session = get_db().session()
        try:
            fn(session)
        finally:
            session.close()

    run.__name__ = getattr(fn, "__name__", "job")
    return run


class JobLocked(Exception):
    """Another worker is running the job, or ran it moments ago."""


def core_jobs() -> list[ScheduledJob]:
    """Jobs of core itself, which is not a module and has no extension point to fill:
    the removal for good of old deleted records (``app.core.trash``), of the entries of
    the change log whose term is over (``app.core.audit.retention``) and of the files
    forms kept while they were shown again with errors (``app.core.storage.held``), the
    notes of old changes of the sign-in data (``app.core.auth.sign_in_changes``), and the
    notice about unusually many opened or exported cards (``app.core.watch``)."""
    # Imported here: ``app.core.trash`` imports this module for ``ScheduledJob``.
    from app.core.audit.retention import JOBS as AUDIT_JOBS
    from app.core.auth.sign_in_changes import KEEP_DAYS, drop_old
    from app.core.storage.held import cleanup_job
    from app.core.trash import JOBS as TRASH_JOBS
    from app.core.watch import JOBS as WATCH_JOBS

    held = ScheduledJob(
        "core.held_uploads",
        cleanup_job,
        {"minute": 25},
        description="Remove files kept for forms shown again with errors after two hours",
    )
    changes = ScheduledJob(
        "core.sign_in_changes",
        session_job(drop_old),
        {"hour": 4, "minute": 20},
        description=f"Forget changes of the sign-in data after {KEEP_DAYS} days",
    )
    return [*TRASH_JOBS, *AUDIT_JOBS, held, changes, *WATCH_JOBS]


def collect_jobs(registry: ModuleRegistry) -> list[ScheduledJob]:
    """Jobs of core, then of the installed modules in module load order. A module that
    is not installed contributes nothing. Duplicate ids are a programming error."""
    jobs: dict[str, ScheduledJob] = {job.id: job for job in core_jobs()}
    for module, item in registry.extensions(JOB_EXTENSION_POINT):
        if not isinstance(item, ScheduledJob):
            raise TypeError(f"{module}: {JOB_EXTENSION_POINT} items must be ScheduledJob")
        if item.id in jobs:
            raise RuntimeError(f"Duplicate scheduled job id {item.id}")
        jobs[item.id] = item
    return list(jobs.values())


def find_job(registry: ModuleRegistry, job_id: str) -> ScheduledJob | None:
    return next((j for j in collect_jobs(registry) if j.id == job_id), None)


def _jobs_dir(settings: Settings) -> Path:
    path = settings.data_dir / JOBS_DIR_NAME
    path.mkdir(parents=True, exist_ok=True)
    return path


@contextlib.contextmanager
def job_lock(settings: Settings, job: ScheduledJob, *, respect_interval: bool) -> Iterator[None]:
    """Cross-process lock ``data/jobs/<id>.lock`` plus a ``<id>.last`` start marker."""
    folder = _jobs_dir(settings)
    lock = folder / f"{job.id}.lock"
    marker = folder / f"{job.id}.last"
    for _attempt in range(2):
        try:
            fd = os.open(lock, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
        except FileExistsError:
            try:
                age = time.time() - lock.stat().st_mtime
            except FileNotFoundError:
                continue  # released between the two calls: retry
            if age < -CLOCK_SLACK_SECONDS:
                log.warning(
                    "Removing the lock of job %s: it is dated %.0f s ahead of the clock",
                    job.id,
                    -age,
                )
                with contextlib.suppress(FileNotFoundError):
                    lock.unlink()
                continue
            if age > LOCK_STALE_SECONDS:
                log.warning("Removing stale lock of job %s (%.0f s old)", job.id, age)
                with contextlib.suppress(FileNotFoundError):
                    lock.unlink()
                continue
            raise JobLocked(job.id) from None
        else:
            with os.fdopen(fd, "w", encoding="utf-8") as fh:
                fh.write(str(os.getpid()))
            break
    else:
        raise JobLocked(job.id)
    try:
        if respect_interval:
            try:
                last = float(marker.read_text(encoding="utf-8").strip() or 0)
            except (OSError, ValueError):
                last = 0.0
            since = time.time() - last
            if since < -CLOCK_SLACK_SECONDS:
                # Written once only: the marker of this run replaces it.
                log.warning(
                    "The last run of job %s is dated %.0f s ahead of the clock: not counted",
                    job.id,
                    -since,
                )
            elif since < job.min_interval_seconds:
                raise JobLocked(job.id)
        marker.write_text(str(time.time()), encoding="utf-8")
        yield
    finally:
        with contextlib.suppress(FileNotFoundError):
            lock.unlink()


def run_job(settings: Settings, job: ScheduledJob, *, manual: bool = False) -> bool:
    """Run one job under its lock. Returns True when it ran and finished without error.

    Never raises: a failing job is logged (id and exception type, no message: it may
    contain personal data) and the scheduler keeps going. ``manual`` runs (CLI) ignore
    the minimum interval but still wait for no other run to hold the lock.
    """
    try:
        with job_lock(settings, job, respect_interval=not manual):
            started = time.monotonic()
            job.func()
            log.info("Job %s finished in %.1f s", job.id, time.monotonic() - started)
            return True
    except JobLocked:
        log.info("Job %s skipped: another worker is running it or just ran it", job.id)
    except Exception as e:
        log.error("Job %s failed: %s", job.id, type(e).__name__)
    return False


def start_job_scheduler(settings: Settings, registry: ModuleRegistry) -> BackgroundScheduler | None:
    """Schedule every module job; None in tests or when no module contributes a job."""
    if settings.env == "test":
        return None
    jobs = collect_jobs(registry)
    if not jobs:
        return None
    tz = ZoneInfo(settings.timezone)
    scheduler = BackgroundScheduler(timezone=tz)
    for job in jobs:
        scheduler.add_job(
            run_job,
            CronTrigger(timezone=tz, **job.cron),
            args=[settings, job],
            id=f"scm-job-{job.id}",
            coalesce=True,
            max_instances=1,
            misfire_grace_time=job.misfire_grace_time,
        )
    scheduler.start()
    log.info("Scheduled %d module job(s): %s", len(jobs), ", ".join(j.id for j in jobs))
    return scheduler


def stop_job_scheduler(scheduler: BackgroundScheduler | None) -> None:
    if scheduler is not None:
        scheduler.shutdown(wait=False)
