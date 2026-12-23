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
    UnsupportedDatabase,
    create_backup,
    list_backups,
    sqlite_path,
    sweep_leftovers,
)
from app.core.config import Settings
from app.core.db import utcnow

log = logging.getLogger("scm.backup")

# With several uvicorn workers every worker runs the scheduler: the file lock prevents
# overlap and this window prevents a second worker from making a duplicate right after.
MIN_INTERVAL = timedelta(hours=12)


def run_scheduled_backup(settings: Settings) -> None:
    now = utcnow()
    # A copy dated later than now was made while the clock was ahead: it says nothing.
    latest = next((b for b in list_backups(settings) if b.created_at <= now), None)
    if latest is not None and now - latest.created_at < MIN_INTERVAL:
        log.info("Scheduled backup skipped: a recent backup already exists")
        return
    try:
        create_backup(settings)
    except BackupLocked:
        log.info("Scheduled backup skipped: another run holds the lock")
    except BackupError:
        log.error("Scheduled backup failed; see data/backups/status.json")


def start_backup_scheduler(settings: Settings) -> BackgroundScheduler | None:
    """Start the daily job unless disabled, in tests, or on a non-SQLite database."""
    if settings.env != "test":
        sweep_leftovers(settings)
    if not settings.backup_enabled or settings.env == "test":
        return None
    try:
        sqlite_path(settings)
    except UnsupportedDatabase:
        log.warning("Automatic backups disabled: the database is not SQLite (use pg_dump)")
        return None
    tz = ZoneInfo(settings.timezone)
    scheduler = BackgroundScheduler(timezone=tz)
    scheduler.add_job(
        run_scheduled_backup,
        CronTrigger(hour=settings.backup_cron_hour, minute=0, timezone=tz),
        args=[settings],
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
