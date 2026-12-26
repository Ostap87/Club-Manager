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
personal data) and never stop the scheduler. ``data/jobs/<id>.failed`` stays until the
job works again (:func:`failing`): that is how the owner is told.

**Missed nights.** A club's computer is often off at night. Every ``CATCH_UP_MINUTES`` (and
soon after the start, and after a sleep) :func:`catch_up` runs once each nightly job whose
last hour passed without it, or that could not begin (:class:`JobPostponed`). One run,
however many nights were missed; not later than ``ScheduledJob.catch_up`` after that hour,
or the next night would follow at once; and a job whose work is about "today" (``same_day``)
only on that same day. A run that failed is not
repeated before its next hour; one that was cut off (its lock was left) is.
"""

from __future__ import annotations

import contextlib
import json
import logging
import os
import re
import secrets
import threading
import time
from collections.abc import Callable, Iterable, Iterator
from contextvars import ContextVar
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from datetime import time as clock_time
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

from apscheduler.schedulers.background import BackgroundScheduler
from apscheduler.triggers.cron import CronTrigger
from apscheduler.triggers.interval import IntervalTrigger
from sqlalchemy.orm import Session

from app.core.config import Settings
from app.core.db import get_db, utcnow
from app.core.modules.registry import ModuleRegistry

log = logging.getLogger("scm.jobs")

JOB_EXTENSION_POINT = "scheduler.job"
JOBS_DIR_NAME = "jobs"
LOCK_STALE_SECONDS = 30 * 60
# Two readings of one clock may differ by a moment (the file system's time and the
# program's); more than this ahead of now is a clock that was ahead.
CLOCK_SLACK_SECONDS = 60
# A running job freshens its lock this often, so that a long one is not taken for dead.
LOCK_BEAT_SECONDS = 300
# How often the missed nights are looked for, and how soon after the start.
CATCH_UP_MINUTES = 10
CATCH_UP_FIRST = timedelta(minutes=2)
# Just after its hour a job is the scheduler's own, which may be a moment late.
CATCH_UP_AFTER = timedelta(minutes=5)
# A job that runs all day long is failing when it has not worked for this long: one
# failure is put right by the next run.
FAILING_AFTER = timedelta(hours=1)
FAILING_TIMES = 3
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
    # A nightly job the computer slept through is run later, at most this long after.
    catch_up: timedelta = timedelta(hours=20)
    # Its work is about "today": made up on the same day or not at all.
    same_day: bool = False

    @property
    def nightly(self) -> bool:
        """Once a day at a fixed time."""
        return set(self.cron) <= {"hour", "minute"} and isinstance(self.cron.get("hour"), int)

    @property
    def quiet_level(self) -> int:
        """The level at which the log tells of a run without anything to say: one that comes
        back every few minutes would bury the rest."""
        return logging.DEBUG if set(self.cron) <= {"minute", "second"} else logging.INFO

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


class JobCutOff(Exception):
    """The run before this one never came to its end (the power, a kill)."""


class JobPostponed(Exception):
    """Raised by a job that could not begin now (what it needs is held by somebody else): the
    run counts neither as done nor as failed, and :func:`catch_up` tries it again."""


# The errors the present run of a job caught by itself; None outside a run.
_caught: ContextVar[list[Exception] | None] = ContextVar("scm_job_caught", default=None)


def partly_failed(error: Exception) -> None:
    """Called where a job catches the error of one club and goes on with the next: the run
    as a whole then counts as failed (:func:`failing`). Outside a job it does nothing."""
    caught = _caught.get()
    if caught is not None:
        caught.append(error)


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


def _now() -> float:
    return time.time()


def _jobs_dir(settings: Settings) -> Path:
    path = settings.data_dir / JOBS_DIR_NAME
    path.mkdir(parents=True, exist_ok=True)
    return path


@contextlib.contextmanager
def job_lock(
    settings: Settings,
    job: ScheduledJob,
    *,
    respect_interval: bool,
    due: datetime | None = None,
) -> Iterator[None]:
    """Cross-process lock ``data/jobs/<id>.lock`` plus a ``<id>.last`` start marker. With
    ``due`` the job is skipped when it has run since then; a run that was cut off (its lock
    is still there, long after) does not count, nor does a :class:`JobPostponed`."""
    cut_off = False
    place = str(_jobs_dir(settings) / job.id)
    if place in _running:
        # Of this very process: alive, however old the lock looks after a sleep.
        raise JobLocked(job.id)
    folder = _jobs_dir(settings)
    lock = folder / f"{job.id}.lock"
    marker = folder / f"{job.id}.last"
    token = f"{os.getpid()} {secrets.token_hex(8)}"
    for _attempt in range(2):
        try:
            fd = os.open(lock, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
        except FileExistsError:
            try:
                age = _now() - lock.stat().st_mtime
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
                try:
                    lock.unlink()
                    cut_off = True
                except FileNotFoundError:
                    pass
                continue
            raise JobLocked(job.id) from None
        else:
            with os.fdopen(fd, "w", encoding="utf-8") as fh:
                fh.write(token)
            break
    else:
        raise JobLocked(job.id)
    try:
        if respect_interval or due is not None:
            last = _started(marker)
            since = _now() - last
            if since < -CLOCK_SLACK_SECONDS:
                # Written once only: the marker of this run replaces it.
                log.warning(
                    "The last run of job %s is dated %.0f s ahead of the clock: not counted",
                    job.id,
                    -since,
                )
            elif due is not None and last >= due.timestamp() and not cut_off:
                raise JobLocked(job.id)
            elif respect_interval and since < job.min_interval_seconds:
                # Also after a dead lock: two workers may have found it at once.
                raise JobLocked(job.id)
        if cut_off:
            _record(settings, job, JobCutOff())  # the end of this run says otherwise
        before = _started(marker)
        marker.write_text(str(_now()), encoding="utf-8")
        _running.add(place)
        try:
            with beating(lock, token, LOCK_BEAT_SECONDS):
                yield
        except JobPostponed:
            # As if it had not run. Where the run before it does not count (there was none, it
            # was cut off, or is dated ahead) long ago is written: "never" would mean that
            # nothing was missed.
            known = not cut_off and 0 < before <= _now() + CLOCK_SLACK_SECONDS
            marker.write_text(str(before if known else 1.0), encoding="utf-8")
            raise
        finally:
            _running.discard(place)
    finally:
        if holds(lock, token):
            with contextlib.suppress(OSError):
                lock.unlink()


# The jobs this process is running now, by the path of their files.
_running: set[str] = set()


def holds(lock: Path, token: str) -> bool:
    """The lock file is still the one written with ``token``."""
    try:
        return lock.read_text(encoding="utf-8") == token
    except OSError:
        return False


@contextlib.contextmanager
def beating(lock: Path, token: str, seconds: float) -> Iterator[None]:
    """Freshen the lock every ``seconds`` while its owner works. A process that is gone,
    however it ended, freshens nothing: that is how others know, also in another container
    or after a restart, where the number of a process says nothing."""
    done = threading.Event()

    def beat() -> None:
        while not done.wait(seconds):
            if holds(lock, token):
                with contextlib.suppress(OSError):
                    os.utime(lock)

    thread = threading.Thread(target=beat, name="scm-lock-beat", daemon=True)
    thread.start()
    try:
        yield
    finally:
        done.set()
        thread.join(5)  # Windows does not delete a file that is being read


def _started(marker: Path) -> float:
    """When the job last started, 0 when it is not known."""
    try:
        return float(marker.read_text(encoding="utf-8").strip() or 0)
    except (OSError, ValueError):
        return 0.0


# ---- what fails ----------------------------------------------------------------------------


@dataclass(frozen=True)
class Failing:
    """A job that does not work: since when, the last time it failed, how many times."""

    job: ScheduledJob
    since: datetime
    at: datetime
    count: int


def _failure(settings: Settings, job: ScheduledJob) -> Failing | None:
    path = settings.data_dir / JOBS_DIR_NAME / f"{job.id}.failed"
    try:
        kept = json.loads(path.read_text(encoding="utf-8"))
        return Failing(
            job,
            datetime.fromtimestamp(float(kept["since"]), UTC),
            datetime.fromtimestamp(float(kept["at"]), UTC),
            int(kept["count"]),
        )
    except (OSError, ValueError, KeyError, TypeError, OverflowError):
        return None


def _record(settings: Settings, job: ScheduledJob, error: Exception | None) -> None:
    """Keep or drop ``<id>.failed``. The type of the error only: a message may carry a
    name, an address or a path. Never raises: it is about a job that has already ended."""
    path = settings.data_dir / JOBS_DIR_NAME / f"{job.id}.failed"
    try:
        if error is None:
            path.unlink(missing_ok=True)
            return
        known = _failure(settings, job)
        kept = {
            "since": known.since.timestamp() if known else _now(),
            "at": _now(),
            "count": known.count + 1 if known else 1,
            "error": type(error).__name__,
        }
        part = path.with_name(f"{path.name}.{os.getpid()}.part")
        part.write_text(json.dumps(kept), encoding="utf-8")
        os.replace(part, path)
    except OSError as e:
        log.warning("The result of job %s was not kept: %s", job.id, type(e).__name__)


def failing(settings: Settings, jobs: Iterable[ScheduledJob]) -> list[Failing]:
    """The jobs that do not work now: a nightly one from its first failure, one that runs
    all day long when it has not worked for ``FAILING_AFTER``, several times: two failures
    with a night between them, when the computer was off, are not a day of failures."""
    found = (_failure(settings, job) for job in jobs)
    return [f for f in found if f and (f.job.nightly or _lasts(f))]


def _lasts(f: Failing) -> bool:
    return f.count >= FAILING_TIMES and f.at - f.since >= FAILING_AFTER


# ---- running -------------------------------------------------------------------------------


def run_job(
    settings: Settings, job: ScheduledJob, *, manual: bool = False, due: datetime | None = None
) -> bool:
    """Run one job under its lock. Returns True when it ran and finished without error.

    Never raises: a failing job is logged (id and exception type, no message: it may
    contain personal data) and the scheduler keeps going. ``manual`` runs (CLI) ignore
    the minimum interval but still wait for no other run to hold the lock. ``due``: see
    :func:`job_lock`.
    """
    try:
        with job_lock(settings, job, respect_interval=not manual, due=due):
            started = time.monotonic()
            caught: list[Exception] = []
            here = _caught.set(caught)
            try:
                job.func()
            except JobPostponed:
                raise
            except Exception as e:
                _record(settings, job, e)
                raise
            finally:
                _caught.reset(here)
            _record(settings, job, caught[0] if caught else None)
            if caught:
                log.error("Job %s failed in part: %s", job.id, type(caught[0]).__name__)
                return False
            took = time.monotonic() - started
            log.log(job.quiet_level, "Job %s finished in %.1f s", job.id, took)
            return True
    except JobLocked:
        log.log(
            job.quiet_level, "Job %s skipped: another worker is running it or just ran it", job.id
        )
    except JobPostponed:
        log.warning("Job %s could not begin now: it is tried again", job.id)
    except Exception as e:
        log.error("Job %s failed: %s", job.id, type(e).__name__)
    return False


def last_due(settings: Settings, job: ScheduledJob, now: datetime) -> datetime:
    """The latest moment a nightly job was to start, by the installation's clock."""
    tz = ZoneInfo(settings.timezone)
    local = now.astimezone(tz)
    at = clock_time(int(job.cron["hour"]), int(job.cron.get("minute", 0)))
    due = datetime.combine(local.date(), at, tz)
    if due.astimezone(UTC) > now:
        due = datetime.combine(local.date() - timedelta(days=1), at, tz)
    return due.astimezone(UTC)


def run_due(settings: Settings, job: ScheduledJob) -> bool:
    """What the scheduler calls: a nightly job that has already run for its hour (made up,
    or by another worker) is not run again."""
    now = datetime.fromtimestamp(_now(), UTC)
    return run_job(settings, job, due=last_due(settings, job, now) if job.nightly else None)


def catch_up(settings: Settings, jobs: Iterable[ScheduledJob]) -> list[str]:
    """Run each nightly job that missed its last hour, one after another. Returns the ids
    of those started. A job never seen before has missed nothing: its hour counts from
    now on."""
    ran = []
    for job in jobs:
        if not job.nightly:
            continue
        now = datetime.fromtimestamp(_now(), UTC)
        due = last_due(settings, job, now)
        folder = _jobs_dir(settings)
        marker, lock = folder / f"{job.id}.last", folder / f"{job.id}.lock"
        last = _started(marker)
        if not last or last > _now() + CLOCK_SLACK_SECONDS:
            with contextlib.suppress(OSError):
                marker.write_text(str(due.timestamp()), encoding="utf-8")
            continue
        if last >= due.timestamp():
            try:
                if _now() - lock.stat().st_mtime <= LOCK_STALE_SECONDS:
                    continue  # it is running
            except OSError:
                continue  # it ran to its end
        if not CATCH_UP_AFTER <= now - due <= job.catch_up:
            continue
        zone = ZoneInfo(settings.timezone)
        if job.same_day and now.astimezone(zone).date() != due.astimezone(zone).date():
            continue
        log.info("Job %s missed its time: it is run now", job.id)
        before = _started(marker)
        run_job(settings, job, due=due)
        if _started(marker) != before:
            ran.append(job.id)
    return ran


def nightly_jobs(settings: Settings, registry: ModuleRegistry) -> list[ScheduledJob]:
    """What :func:`catch_up` looks after: the backup first, then the others by their hour."""
    from app.core.backup.scheduler import backup_job  # it schedules through this module

    backup = backup_job(settings)
    rest = sorted(
        (j for j in collect_jobs(registry) if j.nightly),
        key=lambda j: (j.cron["hour"], j.cron.get("minute", 0)),
    )
    return [*([backup] if backup else []), *rest]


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
            run_due,
            CronTrigger(timezone=tz, **job.cron),
            args=[settings, job],
            id=f"scm-job-{job.id}",
            coalesce=True,
            max_instances=1,
            misfire_grace_time=job.misfire_grace_time,
        )
    scheduler.add_job(
        catch_up,
        IntervalTrigger(minutes=CATCH_UP_MINUTES, timezone=tz),
        args=[settings, nightly_jobs(settings, registry)],
        id="scm-catch-up",
        next_run_time=utcnow() + CATCH_UP_FIRST,
        coalesce=True,
        max_instances=1,
        misfire_grace_time=None,
    )
    scheduler.start()
    log.info("Scheduled %d module job(s): %s", len(jobs), ", ".join(j.id for j in jobs))
    return scheduler


def stop_job_scheduler(scheduler: BackgroundScheduler | None) -> None:
    if scheduler is not None:
        scheduler.shutdown(wait=False)
