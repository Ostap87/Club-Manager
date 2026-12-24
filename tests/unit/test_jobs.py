"""Generic scheduled jobs (app.core.jobs): collection, lock, interval and error isolation."""

from __future__ import annotations

import logging
from pathlib import Path

import pytest

from app.core import jobs
from app.core.config import DEFAULT_MODULES, Settings
from app.core.modules.registry import ModuleRegistry


def _settings(tmp_path: Path, **kw: object) -> Settings:
    values: dict[str, object] = {"env": "test", "data_dir": tmp_path, "_env_file": None}
    values.update(kw)
    return Settings(**values)  # type: ignore[arg-type]


def _registry(modules: list[str]) -> ModuleRegistry:
    reg = ModuleRegistry()
    reg.load(modules)
    return reg


def test_jobs_are_collected_from_installed_modules_only() -> None:
    ids = {j.id for j in jobs.collect_jobs(_registry(DEFAULT_MODULES))}
    assert {"membership.daily_check", "medical.daily_check"} <= ids
    assert {"core.trash_retention", "core.held_uploads", "core.sign_in_changes"} <= ids
    assert {"notifications.daily_scan", "notifications.dispatch"} <= ids

    without = [m for m in DEFAULT_MODULES if m not in ("app.modules.medical",)]
    ids = {j.id for j in jobs.collect_jobs(_registry(without))}
    assert "medical.daily_check" not in ids
    assert "membership.daily_check" in ids

    # The broadcasts use the notifications' queue and cannot be installed without it.
    gone = ("app.modules.notifications", "app.modules.broadcast", "app.modules.polls")
    no_notify = [m for m in DEFAULT_MODULES if m not in gone]
    ids = {j.id for j in jobs.collect_jobs(_registry(no_notify))}
    assert not any(i.startswith("notifications.") for i in ids)


def test_invalid_job_id_is_rejected() -> None:
    with pytest.raises(ValueError):
        jobs.ScheduledJob("Bad Id!", lambda: None)


def test_lock_prevents_overlap(tmp_path: Path) -> None:
    calls: list[int] = []
    job = jobs.ScheduledJob("t.overlap", lambda: calls.append(1), min_interval_seconds=0)
    settings = _settings(tmp_path)
    with jobs.job_lock(settings, job, respect_interval=False):
        assert jobs.run_job(settings, job) is False  # another "worker" holds the lock
    assert calls == []
    assert jobs.run_job(settings, job) is True
    assert calls == [1]
    assert not (tmp_path / "jobs" / "t.overlap.lock").exists()


def test_stale_lock_is_removed(tmp_path: Path) -> None:
    import os
    import time

    job = jobs.ScheduledJob("t.stale", lambda: None, min_interval_seconds=0)
    settings = _settings(tmp_path)
    lock = tmp_path / "jobs" / "t.stale.lock"
    lock.parent.mkdir(parents=True)
    lock.write_text("1", encoding="utf-8")
    old = time.time() - jobs.LOCK_STALE_SECONDS - 10
    os.utime(lock, (old, old))
    assert jobs.run_job(settings, job) is True


def test_second_worker_skips_the_same_tick(tmp_path: Path) -> None:
    calls: list[int] = []
    job = jobs.ScheduledJob("t.tick", lambda: calls.append(1), min_interval_seconds=600)
    settings = _settings(tmp_path)
    assert jobs.run_job(settings, job) is True
    assert jobs.run_job(settings, job) is False  # e.g. a second uvicorn worker
    assert calls == [1]
    assert jobs.run_job(settings, job, manual=True) is True  # CLI ignores the interval
    assert calls == [1, 1]


def test_failing_job_is_isolated_and_logged_without_message(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    def boom() -> None:
        raise RuntimeError("Ivanenko +380501234567")  # PII must not reach the log

    job = jobs.ScheduledJob("t.boom", boom, min_interval_seconds=0)
    settings = _settings(tmp_path)
    with caplog.at_level(logging.INFO, logger="scm.jobs"):
        assert jobs.run_job(settings, job) is False
    text = caplog.text
    assert "t.boom" in text and "RuntimeError" in text
    assert "Ivanenko" not in text and "380501234567" not in text
    # The lock is released: the next run is not blocked by the failure.
    ok = jobs.ScheduledJob("t.boom", lambda: None, min_interval_seconds=0)
    assert jobs.run_job(settings, ok) is True


def test_scheduler_off_in_tests_and_started_otherwise(tmp_path: Path) -> None:
    reg = _registry(DEFAULT_MODULES)
    assert jobs.start_job_scheduler(_settings(tmp_path), reg) is None
    scheduler = jobs.start_job_scheduler(_settings(tmp_path, env="dev"), reg)
    try:
        assert scheduler is not None
        scheduled = {j.id for j in scheduler.get_jobs()}
        assert "scm-job-medical.daily_check" in scheduled
        job = scheduler.get_job("scm-job-medical.daily_check")
        assert job.coalesce is True and job.misfire_grace_time == 3600
    finally:
        jobs.stop_job_scheduler(scheduler)


def test_a_marker_from_a_clock_that_was_ahead_counts_as_absent(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    """The job ran while the computer's clock was a month ahead; the clock was put right.
    The scheduled runs go on, and the log says once why the marker was not believed."""
    import time

    calls: list[int] = []
    job = jobs.ScheduledJob("t.ahead", lambda: calls.append(1), min_interval_seconds=1)
    settings = _settings(tmp_path)
    marker = tmp_path / "jobs" / "t.ahead.last"
    marker.parent.mkdir(parents=True)
    marker.write_text(str(time.time() + 30 * 86400), encoding="utf-8")
    with caplog.at_level(logging.WARNING, logger="scm.jobs"):
        assert jobs.run_job(settings, job) is True
        assert float(marker.read_text(encoding="utf-8")) <= time.time()
        marker.write_text(str(time.time() - 5), encoding="utf-8")  # a run of five seconds ago
        assert jobs.run_job(settings, job) is True
    assert calls == [1, 1]
    warnings = [r for r in caplog.records if r.levelno == logging.WARNING]
    assert len(warnings) == 1 and "t.ahead" in warnings[0].getMessage()


def test_a_marker_a_moment_ahead_is_another_worker(tmp_path: Path) -> None:
    """Clocks of two readings differ by a moment: that is the other worker's tick."""
    import time

    job = jobs.ScheduledJob("t.moment", lambda: None, min_interval_seconds=600)
    settings = _settings(tmp_path)
    marker = tmp_path / "jobs" / "t.moment.last"
    marker.parent.mkdir(parents=True)
    marker.write_text(str(time.time() + 2), encoding="utf-8")
    assert jobs.run_job(settings, job) is False


def test_a_lock_from_a_clock_that_was_ahead_is_stale(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    import os
    import time

    job = jobs.ScheduledJob("t.lock_ahead", lambda: None, min_interval_seconds=0)
    settings = _settings(tmp_path)
    lock = tmp_path / "jobs" / "t.lock_ahead.lock"
    lock.parent.mkdir(parents=True)
    lock.write_text("1", encoding="utf-8")
    ahead = time.time() + 30 * 86400
    os.utime(lock, (ahead, ahead))
    with caplog.at_level(logging.WARNING, logger="scm.jobs"):
        assert jobs.run_job(settings, job) is True
    warnings = [r for r in caplog.records if r.levelno == logging.WARNING]
    assert len(warnings) == 1 and "t.lock_ahead" in warnings[0].getMessage()
    assert not lock.exists()
