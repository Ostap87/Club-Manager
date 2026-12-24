"""Nightly jobs the computer slept through (``jobs.catch_up``) and the record of a job that
fails (``jobs.failing``)."""

from __future__ import annotations

import os
import threading
from datetime import datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

import pytest

from app.core import jobs
from app.core.config import DEFAULT_MODULES, Settings
from app.core.modules.registry import ModuleRegistry

KYIV = ZoneInfo("Europe/Kyiv")
MORNING = datetime(2026, 11, 10, 10, 0, tzinfo=KYIV)
NIGHT = datetime(2026, 11, 10, 4, 0, tzinfo=KYIV)  # when the job was due


@pytest.fixture
def settings(tmp_path: Path) -> Settings:
    return Settings(env="test", data_dir=tmp_path, timezone="Europe/Kyiv", _env_file=None)  # type: ignore[call-arg]


@pytest.fixture
def clock(monkeypatch: pytest.MonkeyPatch) -> list[datetime]:
    """The one clock of the job markers; change ``clock[0]``."""
    now = [MORNING]
    monkeypatch.setattr(jobs, "_now", lambda: now[0].timestamp())
    return now


def _job(calls: list[str], id: str = "t.night", **kw: object) -> jobs.ScheduledJob:
    return jobs.ScheduledJob(id, lambda: calls.append(id), {"hour": 4, "minute": 0}, **kw)  # type: ignore[arg-type]


def _ran(settings: Settings, moment: datetime, id: str = "t.night") -> Path:
    marker = settings.data_dir / "jobs" / f"{id}.last"
    marker.parent.mkdir(parents=True, exist_ok=True)
    marker.write_text(str(moment.timestamp()), encoding="utf-8")
    return marker


def test_a_missed_night_is_made_up_once(settings: Settings, clock: list[datetime]) -> None:
    calls: list[str] = []
    job = _job(calls)
    _ran(settings, NIGHT - timedelta(days=5))  # off for days: one run, not five
    assert jobs.catch_up(settings, [job]) == ["t.night"]
    for _restart in range(3):
        clock[0] += timedelta(minutes=5)
        assert jobs.catch_up(settings, [job]) == []
    assert calls == ["t.night"]
    clock[0] = MORNING + timedelta(days=1)  # and the next missed night again
    assert jobs.catch_up(settings, [job]) == ["t.night"]


def test_a_night_that_was_not_missed(settings: Settings, clock: list[datetime]) -> None:
    calls: list[str] = []
    _ran(settings, NIGHT + timedelta(seconds=2))
    assert jobs.catch_up(settings, [_job(calls)]) == []
    assert calls == []


def test_too_late_waits_for_the_next_night(settings: Settings, clock: list[datetime]) -> None:
    calls: list[str] = []
    _ran(settings, NIGHT - timedelta(days=1))
    clock[0] = NIGHT + timedelta(hours=21)  # 01:00, the next run is in three hours
    assert jobs.catch_up(settings, [_job(calls)]) == []


def test_a_job_about_the_day_is_not_run_on_another_day(
    settings: Settings, clock: list[datetime]
) -> None:
    calls: list[str] = []
    job = _job(calls, same_day=True)
    _ran(settings, NIGHT - timedelta(days=1), job.id)
    clock[0] = datetime(2026, 11, 11, 0, 30, tzinfo=KYIV)
    assert jobs.catch_up(settings, [job]) == []
    clock[0] = datetime(2026, 11, 10, 23, 30, tzinfo=KYIV)
    assert jobs.catch_up(settings, [job]) == ["t.night"]


def test_a_new_program_has_missed_nothing(settings: Settings, clock: list[datetime]) -> None:
    """The first start is no reason to run every nightly job; a computer that is always off
    at night still has them from the next day on."""
    calls: list[str] = []
    job = _job(calls, min_interval_seconds=3600)
    assert jobs.catch_up(settings, [job]) == []
    clock[0] = NIGHT + timedelta(days=1, hours=6)
    assert jobs.catch_up(settings, [job]) == ["t.night"]


def test_a_first_start_just_before_the_hour_does_not_hold_the_job_up(
    settings: Settings, clock: list[datetime]
) -> None:
    calls: list[str] = []
    job = _job(calls, min_interval_seconds=3600)
    clock[0] = NIGHT - timedelta(minutes=10)
    assert jobs.catch_up(settings, [job]) == []
    clock[0] = NIGHT + timedelta(seconds=1)
    assert jobs.run_due(settings, job) is True


def test_only_nightly_jobs_are_made_up(settings: Settings, clock: list[datetime]) -> None:
    often = jobs.ScheduledJob("t.often", lambda: None, {"minute": "*/5"})
    hourly = jobs.ScheduledJob("t.hourly", lambda: None, {"minute": 25})
    assert jobs.catch_up(settings, [often, hourly]) == []
    assert not (settings.data_dir / "jobs" / "t.often.last").exists()


def test_the_scheduled_run_and_the_made_up_one_are_one(
    settings: Settings, clock: list[datetime]
) -> None:
    """The computer woke up at 04:40: the scheduler runs what it still may, the catch-up
    looks at the same moment. Whoever is second does nothing, also minutes later."""
    calls: list[str] = []
    job = _job(calls)
    _ran(settings, NIGHT - timedelta(days=1))
    clock[0] = NIGHT + timedelta(minutes=40)
    assert jobs.catch_up(settings, [job]) == ["t.night"]
    clock[0] += timedelta(minutes=8)
    assert jobs.run_due(settings, job) is False
    assert calls == ["t.night"]


def test_two_processes_at_once_run_it_once(settings: Settings) -> None:
    """By the real clock: a lock file has the time of the file system."""
    calls: list[str] = []
    now = datetime.now(KYIV)
    cron = {"hour": (now - timedelta(hours=2)).hour, "minute": 0}
    job = jobs.ScheduledJob("t.night", lambda: calls.append("x"), cron)
    _ran(settings, now - timedelta(days=2))
    gate = threading.Barrier(6)

    def process() -> None:
        gate.wait()
        jobs.catch_up(settings, [job])

    threads = [threading.Thread(target=process) for _ in range(6)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert calls == ["x"]


def test_a_run_cut_off_by_the_power_is_repeated(settings: Settings, clock: list[datetime]) -> None:
    calls: list[str] = []
    job = _job(calls)
    _ran(settings, NIGHT)
    lock = settings.data_dir / "jobs" / "t.night.lock"  # nobody removed it
    lock.write_text("1", encoding="utf-8")
    os.utime(lock, (NIGHT.timestamp(), NIGHT.timestamp()))
    assert jobs.catch_up(settings, [job]) == ["t.night"]
    assert jobs.catch_up(settings, [job]) == []


def test_a_failed_job_does_not_stop_the_others_and_is_not_hammered(
    settings: Settings, clock: list[datetime]
) -> None:
    calls: list[str] = []

    def boom() -> None:
        calls.append("boom")
        raise RuntimeError("Somebody +380000000000")

    bad = jobs.ScheduledJob("t.bad", boom, {"hour": 4, "minute": 0})
    good = _job(calls, "t.good")
    for job in (bad, good):
        _ran(settings, NIGHT - timedelta(days=1), job.id)
    assert jobs.catch_up(settings, [bad, good]) == ["t.bad", "t.good"]
    clock[0] += timedelta(minutes=10)
    assert jobs.catch_up(settings, [bad, good]) == []
    assert calls == ["boom", "t.good"]


def test_the_failure_is_kept_until_the_job_works(settings: Settings, clock: list[datetime]) -> None:
    broken = [True]

    def work() -> None:
        if broken[0]:
            raise RuntimeError("Somebody +380000000000 C:/Users/somebody")

    job = jobs.ScheduledJob("t.night", work, {"hour": 4, "minute": 0})
    assert jobs.failing(settings, [job]) == []
    jobs.run_job(settings, job, manual=True)
    first = clock[0]
    clock[0] += timedelta(days=1)
    jobs.run_job(settings, job, manual=True)
    (found,) = jobs.failing(settings, [job])
    assert (found.job.id, found.since.timestamp()) == ("t.night", first.timestamp())
    assert found.count == 2
    kept = (settings.data_dir / "jobs" / "t.night.failed").read_text(encoding="utf-8")
    assert "Somebody" not in kept and "Users" not in kept and "RuntimeError" in kept
    broken[0] = False
    assert jobs.run_job(settings, job, manual=True) is True
    assert jobs.failing(settings, [job]) == []


def test_a_frequent_job_may_stumble(settings: Settings, clock: list[datetime]) -> None:
    """Every two minutes: one failure is put right by the next run; an hour of them is not."""

    def boom() -> None:
        raise RuntimeError

    job = jobs.ScheduledJob("t.often", boom, {"minute": "*/2"}, min_interval_seconds=0)
    jobs.run_job(settings, job)
    assert jobs.failing(settings, [job]) == []
    clock[0] += timedelta(minutes=61)
    jobs.run_job(settings, job)
    assert [f.job.id for f in jobs.failing(settings, [job])] == ["t.often"]


def test_a_damaged_record_is_no_failure(settings: Settings, clock: list[datetime]) -> None:
    job = _job([])
    folder = settings.data_dir / "jobs"
    folder.mkdir(parents=True)
    for text in ("", "[]", '{"since": "x"}', '{"since": 1e99, "at": 1, "count": 1}'):
        (folder / "t.night.failed").write_text(text, encoding="utf-8")
        assert jobs.failing(settings, [job]) == []


def test_the_spring_night_without_the_hour(settings: Settings, clock: list[datetime]) -> None:
    """03:30 does not exist on 29 March 2026 in Kyiv."""
    calls: list[str] = []
    job = jobs.ScheduledJob("t.night", lambda: calls.append("x"), {"hour": 3, "minute": 30})
    _ran(settings, datetime(2026, 3, 28, 3, 30, tzinfo=KYIV))
    clock[0] = datetime(2026, 3, 29, 9, 0, tzinfo=KYIV)
    assert jobs.catch_up(settings, [job]) == ["t.night"]
    assert jobs.catch_up(settings, [job]) == []


def test_every_job_has_a_name_for_people() -> None:
    from app.core import i18n
    from app.core.i18n import get_translator

    reg = ModuleRegistry()
    reg.load(DEFAULT_MODULES)
    i18n.setup(["uk"], [m.locale_dir for m in reg.all() if m.locale_dir])
    catalog = get_translator("uk").catalog
    missing = [j.id for j in jobs.collect_jobs(reg) if f"job.{j.id}" not in catalog]
    assert missing == []


def test_jobs_about_the_day_are_marked() -> None:
    reg = ModuleRegistry()
    reg.load(DEFAULT_MODULES)
    found = {j.id for j in jobs.collect_jobs(reg) if j.same_day}
    assert found == {"membership.daily_check", "medical.daily_check"}


def test_the_backup_is_made_up_first(tmp_path: Path) -> None:
    live = Settings(env="dev", data_dir=tmp_path, _env_file=None)  # type: ignore[call-arg]
    reg = ModuleRegistry()
    reg.load(DEFAULT_MODULES)
    nightly = jobs.nightly_jobs(live, reg)
    assert nightly[0].id == "core.backup"
    assert {"core.trash_retention", "cloud.verify"} <= {j.id for j in nightly}
    off = Settings(env="dev", data_dir=tmp_path, backup_enabled=False, _env_file=None)  # type: ignore[call-arg]
    assert "core.backup" not in {j.id for j in jobs.nightly_jobs(off, reg)}
