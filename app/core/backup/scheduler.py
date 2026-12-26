"""Daily backup job (APScheduler ``BackgroundScheduler``) started from the app lifespan."""

from __future__ import annotations

import logging
from datetime import timedelta
from zoneinfo import ZoneInfo

from apscheduler.schedulers.background import BackgroundScheduler
from apscheduler.triggers.cron import CronTrigger

from app.core.backup.service import (
    BackupError,
    BackupLocked,
    create_backup,
    is_supported,
    list_backups,
    sweep_leftovers,
)
from app.core.config import Settings
from app.core.db import utcnow
from app.core.jobs import JobPostponed, ScheduledJob, run_due

log = logging.getLogger("scm.backup")

# No nightly backup right after one made by hand. A missed night made up in the evening
# (``jobs.catch_up``) must not cost the next one, which is why this is less than half a day;
# several workers are kept apart by the marker of the job.
MIN_INTERVAL = timedelta(hours=6)


def run_scheduled_backup(settings: Settings) -> None:
    """``JobPostponed`` when somebody else holds the lock: the night counts as done only when
    a backup is there. The next look (``jobs.catch_up``) finds the one that was being made,
    or makes it; a lock left by a process that is gone is dead by then."""
    now = utcnow()
    # A copy dated later than now was made while the clock was ahead: it says nothing.
    latest = next((b for b in list_backups(settings) if b.created_at <= now), None)
    if latest is not None and now - latest.created_at < MIN_INTERVAL:
        log.info("Scheduled backup skipped: a recent backup already exists")
        return
    try:
        create_backup(settings)
    except BackupLocked as e:
        raise JobPostponed from e
    except BackupError:
        log.error("Scheduled backup failed; see data/backups/status.json")


def backup_job(settings: Settings) -> ScheduledJob | None:
    """The nightly backup as a job, so that a night the computer slept through is made up
    like the others (``jobs.catch_up``); None when the program makes no backups itself. Its
    failures are in ``data/backups/status.json``, not in the record of the jobs."""
    if not settings.backup_enabled or not is_supported(settings):
        return None
    return ScheduledJob(
        "core.backup",
        lambda: run_scheduled_backup(settings),
        {"hour": settings.backup_cron_hour, "minute": 0},
        description="Make the nightly backup",
        # Made up at the latest so that the next night's is not "right after" it.
        catch_up=timedelta(hours=24) - MIN_INTERVAL - timedelta(hours=1),
    )


def start_backup_scheduler(settings: Settings) -> BackgroundScheduler | None:
    """Start the daily job unless disabled, in tests, or on a non-SQLite database."""
    if settings.env != "test":
        sweep_leftovers(settings)
    if not settings.backup_enabled or settings.env == "test":
        return None
    job = backup_job(settings)
    if job is None:
        log.warning("Automatic backups disabled: the database is not SQLite (use pg_dump)")
        return None
    tz = ZoneInfo(settings.timezone)
    scheduler = BackgroundScheduler(timezone=tz)
    scheduler.add_job(
        run_due,
        CronTrigger(timezone=tz, **job.cron),
        args=[settings, job],
        id="scm-daily-backup",
        coalesce=True,
        max_instances=1,
        misfire_grace_time=3600,
    )
    scheduler.start()
    log.info("Daily backup scheduled at %02d:00 %s", settings.backup_cron_hour, settings.timezone)
    return scheduler


def stop_backup_scheduler(scheduler: BackgroundScheduler | None) -> None:
    if scheduler is not None:
        scheduler.shutdown(wait=False)
