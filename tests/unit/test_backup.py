"""Backup service: archive contents, restore round-trip, retention, status, lock."""

from __future__ import annotations

import json
import os
import sqlite3
import time
import zipfile
from contextlib import closing
from datetime import datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

import pytest
from alembic import command

from app import cli
from app.core import backup, jobs, migrate
from app.core.backup import scheduler, service
from app.core.backup.scheduler import run_scheduled_backup, start_backup_scheduler
from app.core.backup.service import LOCK_NAME, LOCK_STALE_SECONDS, backup_lock, get_health
from app.core.config import Settings
from app.core.db import utcnow
from tests.conftest import clock_was_ahead, make_settings

pytestmark = pytest.mark.sqlite_only("the built-in backups are of SQLite; PostgreSQL has pg_dump")


@pytest.fixture
def data(settings: Settings) -> Settings:
    """A data dir with a marker row in the DB, two uploads and a secret key."""
    settings.ensure_dirs()
    with closing(sqlite3.connect(settings.data_dir / "scm.db")) as conn, conn:
        conn.execute("CREATE TABLE backup_marker (value TEXT)")
        conn.execute("INSERT INTO backup_marker VALUES ('original')")
    photo = settings.uploads_dir / "club1" / "photos" / "a.jpg"
    photo.parent.mkdir(parents=True)
    photo.write_bytes(b"original-photo")
    (settings.uploads_dir / "doc.pdf").write_bytes(b"%PDF-demo")
    (settings.data_dir / ".secret_key").write_text("not-in-backup", encoding="utf-8")
    return settings


def marker(settings: Settings) -> list[str]:
    with closing(sqlite3.connect(settings.data_dir / "scm.db")) as conn, conn:
        return [r[0] for r in conn.execute("SELECT value FROM backup_marker")]


def fake_zip(settings: Settings, name: str) -> Path:
    path = settings.backups_dir / name
    path.write_bytes(b"old")
    return path


# ---- create -----------------------------------------------------------------------------


def test_backup_contains_db_uploads_and_manifest(data: Settings) -> None:
    info = backup.create_backup(data)

    assert backup.service.BACKUP_RE.match(info.name)
    assert info.path.parent == data.backups_dir
    assert not list(data.backups_dir.glob("*.part"))
    with zipfile.ZipFile(info.path) as zf:
        names = set(zf.namelist())
        manifest = json.loads(zf.read("manifest.json"))
        db_bytes = zf.read("scm.db")
    assert {"scm.db", "manifest.json", "uploads/club1/photos/a.jpg", "uploads/doc.pdf"} <= names
    assert not any(".secret_key" in n or n.startswith("backups/") for n in names)
    assert manifest["format_version"] == 1
    assert manifest["file_count"] == 2
    assert manifest["db_size"] == len(db_bytes)
    assert manifest["alembic_revisions"], "alembic revisions must be recorded"
    assert datetime.fromisoformat(manifest["created_at"]).tzinfo is not None


def test_snapshot_is_a_valid_database(data: Settings, tmp_path: Path) -> None:
    info = backup.create_backup(data)
    with zipfile.ZipFile(info.path) as zf:
        zf.extract("scm.db", tmp_path)
    with closing(sqlite3.connect(tmp_path / "scm.db")) as conn, conn:
        assert conn.execute("PRAGMA integrity_check").fetchone() == ("ok",)
        assert conn.execute("SELECT value FROM backup_marker").fetchall() == [("original",)]


def test_two_backups_in_the_same_second_get_distinct_names(data: Settings) -> None:
    a = backup.create_backup(data)
    b = backup.create_backup(data)
    assert a.name != b.name
    assert [x.name for x in backup.list_backups(data)][:2] == sorted([a.name, b.name])[::-1]


def test_non_sqlite_database_is_rejected(tmp_path: Path) -> None:
    s = make_settings(tmp_path, database_url="postgresql+psycopg://u:p@localhost/scm")
    with pytest.raises(backup.UnsupportedDatabase, match="pg_dump"):
        backup.create_backup(s)


# ---- retention --------------------------------------------------------------------------


def test_retention_keeps_newest(data: Settings) -> None:
    data.backup_retention_count = 2
    data.backups_dir.mkdir(parents=True, exist_ok=True)
    fake_zip(data, "scm-backup-20200101-030000.zip")
    fake_zip(data, "scm-backup-20200102-030000.zip")
    fake_zip(data, "scm-backup-20200103-030000.zip")
    unrelated = fake_zip(data, "notes.zip")

    info = backup.create_backup(data)

    remaining = [b.name for b in backup.list_backups(data)]
    assert remaining == [info.name, "scm-backup-20200103-030000.zip"]
    assert unrelated.exists(), "files that are not backups are never deleted"


# ---- status -----------------------------------------------------------------------------


def test_status_written_on_success(data: Settings) -> None:
    info = backup.create_backup(data)
    status = backup.read_status(data)
    assert status is not None
    assert status["ok"] is True
    assert status["file"] == info.name
    assert status["size"] == info.size
    assert status["error"] is None
    assert status["duration_seconds"] >= 0
    assert get_health(data).level == "ok"


def test_status_written_on_error_without_paths(data: Settings) -> None:
    earlier = backup.create_backup(data)
    (data.data_dir / "scm.db").rename(data.data_dir / "moved.db")

    with pytest.raises(backup.BackupError):
        backup.create_backup(data)

    status = backup.read_status(data)
    assert status is not None
    assert status["ok"] is False
    assert status["error"]
    assert str(data.data_dir) not in status["error"]
    assert status["last_success_at"], "the previous success is remembered"
    assert status["last_success_file"] == earlier.name
    assert status["last_success_size"] == earlier.size
    assert get_health(data).level == "error"
    assert not list(data.backups_dir.glob("*.part"))


def test_health_levels(data: Settings) -> None:
    assert get_health(data).level == "never"
    backup.create_backup(data)
    assert get_health(data).level == "ok"
    later = utcnow() + timedelta(hours=49)
    assert get_health(data, now=later).level == "warn"
    # Put back a little, the clock says nothing new; far ahead, the moment is no proof.
    assert get_health(data, now=utcnow() - timedelta(minutes=5)).level == "ok"
    assert get_health(data, now=utcnow() - timedelta(days=30)).level == "warn"


# ---- lock -------------------------------------------------------------------------------


def test_lock_prevents_concurrent_runs(data: Settings) -> None:
    info = backup.create_backup(data)
    with backup_lock(data):
        with pytest.raises(backup.BackupLocked):
            backup.create_backup(data)
        with pytest.raises(backup.BackupLocked):
            backup.restore_backup(data, info.path)
    assert not (data.backups_dir / LOCK_NAME).exists()
    assert marker(data) == ["original"]
    backup.create_backup(data)  # released afterwards


def test_stale_lock_is_taken_over(data: Settings) -> None:
    lock = data.backups_dir / LOCK_NAME
    lock.write_text("12345", encoding="utf-8")
    old = time.time() - LOCK_STALE_SECONDS - 60
    os.utime(lock, (old, old))
    backup.create_backup(data)
    assert not lock.exists()
    # The same when the clock was ahead while it was written.
    lock.write_text("12345", encoding="utf-8")
    ahead = time.time() + LOCK_STALE_SECONDS + 3600
    os.utime(lock, (ahead, ahead))
    backup.create_backup(data)


def test_a_fresh_lock_is_left_alone(data: Settings) -> None:
    lock = data.backups_dir / LOCK_NAME
    lock.write_text("another", encoding="utf-8")
    with pytest.raises(backup.BackupLocked, match="try again in 5 minutes"):
        backup.create_backup(data)
    assert lock.read_text(encoding="utf-8") == "another"


def test_a_long_backup_keeps_its_lock_alive(
    data: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(service, "LOCK_BEAT_SECONDS", 0.05)
    lock = data.backups_dir / LOCK_NAME
    old = time.time() - LOCK_STALE_SECONDS - 60
    with backup_lock(data):
        os.utime(lock, (old, old))
        # Of this process: it is known to be alive before the lock is freshened, too.
        with pytest.raises(backup.BackupLocked):
            backup.create_backup(data)
        end = time.monotonic() + 5
        while lock.stat().st_mtime < old + 60 and time.monotonic() < end:
            time.sleep(0.02)
        assert time.time() - lock.stat().st_mtime < LOCK_STALE_SECONDS
        lock.write_text("another", encoding="utf-8")
    assert lock.read_text(encoding="utf-8") == "another"  # only its own is removed


def test_two_that_find_the_same_dead_lock(data: Settings, monkeypatch: pytest.MonkeyPatch) -> None:
    lock = data.backups_dir / LOCK_NAME
    lock.write_text("12345", encoding="utf-8")
    old = time.time() - LOCK_STALE_SECONDS - 60
    os.utime(lock, (old, old))
    real = time.sleep

    def meanwhile(seconds: float) -> None:
        if seconds == service.LOCK_SETTLE_SECONDS:
            lock.write_text("another", encoding="utf-8")
        real(0)

    monkeypatch.setattr(service.time, "sleep", meanwhile)
    with pytest.raises(backup.BackupLocked):
        backup.create_backup(data)
    assert lock.read_text(encoding="utf-8") == "another"


# ---- restore ----------------------------------------------------------------------------


def test_restore_round_trip_keeps_previous_data(data: Settings) -> None:
    info = backup.create_backup(data)
    with closing(sqlite3.connect(data.data_dir / "scm.db")) as conn, conn:
        conn.execute("UPDATE backup_marker SET value = 'changed'")
    (data.uploads_dir / "club1" / "photos" / "a.jpg").write_bytes(b"changed-photo")
    (data.uploads_dir / "new.jpg").write_bytes(b"added-after-backup")

    previous = backup.restore_backup(data, info.path)

    assert marker(data) == ["original"]
    assert (data.uploads_dir / "club1" / "photos" / "a.jpg").read_bytes() == b"original-photo"
    assert not (data.uploads_dir / "new.jpg").exists()
    assert previous.name.startswith("restore-previous-")
    assert (previous / "uploads" / "new.jpg").read_bytes() == b"added-after-backup"
    with closing(sqlite3.connect(previous / "scm.db")) as conn, conn:
        assert conn.execute("SELECT value FROM backup_marker").fetchall() == [("changed",)]
    assert (data.data_dir / ".secret_key").read_text(encoding="utf-8") == "not-in-backup"
    assert info.path.exists(), "the backups directory is left in place"
    assert not list(data.data_dir.glob(".restore-tmp-*"))


def test_restore_rejects_zip_without_manifest(data: Settings) -> None:
    bad = data.backups_dir / "scm-backup-20200101-000000.zip"
    with zipfile.ZipFile(bad, "w") as zf:
        zf.write(data.data_dir / "scm.db", "scm.db")
    with pytest.raises(backup.BackupError, match="manifest"):
        backup.restore_backup(data, bad)
    assert marker(data) == ["original"]
    assert not list(data.data_dir.glob("restore-previous-*"))


def test_restore_rejects_corrupt_database(data: Settings) -> None:
    bad = data.backups_dir / "scm-backup-20200101-000000.zip"
    with zipfile.ZipFile(bad, "w") as zf:
        zf.writestr("scm.db", b"this is not sqlite" * 100)
        zf.writestr("manifest.json", json.dumps({"format_version": 1}))
    with pytest.raises(backup.BackupError):
        backup.restore_backup(data, bad)
    assert marker(data) == ["original"]


def test_restore_rejects_path_traversal_members(data: Settings) -> None:
    info = backup.create_backup(data)
    evil = data.backups_dir / "scm-backup-20200101-000000.zip"
    with zipfile.ZipFile(info.path) as src, zipfile.ZipFile(evil, "w") as dst:
        for item in src.infolist():
            dst.writestr(item, src.read(item))
        dst.writestr("uploads/../../escape.txt", b"x")
    with pytest.raises(backup.BackupError, match="unsafe"):
        backup.restore_backup(data, evil)
    assert not (data.data_dir.parent / "escape.txt").exists()
    assert marker(data) == ["original"]


# ---- scheduler and CLI ------------------------------------------------------------------


def test_scheduler_not_started_in_tests_or_when_disabled(data: Settings) -> None:
    assert start_backup_scheduler(data) is None  # env == "test"
    data.env = "prod"
    data.backup_enabled = False
    assert start_backup_scheduler(data) is None


def test_a_backup_made_up_late_does_not_cost_the_next_night(data: Settings) -> None:
    data.backup_enabled = True
    job = scheduler.backup_job(data)
    assert job is not None
    assert job.catch_up + scheduler.MIN_INTERVAL < timedelta(hours=24)


def test_scheduled_run_skips_when_recent_backup_exists(
    data: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    backup.create_backup(data)
    run_scheduled_backup(data)
    assert len(backup.list_backups(data)) == 1
    # The copy is dated in the future, the clock was ahead: it is no reason to skip.
    clock_was_ahead(monkeypatch, scheduler)
    made: list[Settings] = []
    monkeypatch.setattr(scheduler, "create_backup", made.append)
    run_scheduled_backup(data)
    assert made == [data]


def test_a_night_that_met_a_lock_is_made_up(
    data: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A lock left by the power cut: the first look finds it still fresh, a later one makes
    the backup. Nothing is written down as a failure meanwhile."""
    data.backup_enabled = True
    hour = (utcnow() - timedelta(hours=2)).astimezone(ZoneInfo(data.timezone)).hour
    monkeypatch.setattr(data, "backup_cron_hour", hour)
    job = scheduler.backup_job(data)
    assert job is not None
    lock = data.backups_dir / LOCK_NAME
    marker_file = data.data_dir / "jobs" / "core.backup.last"
    for before in (time.time() - 26 * 3600, None):  # None: the first night ever
        if before is None:
            marker_file.unlink()
            for made in backup.list_backups(data):
                made.path.unlink()
        else:
            marker_file.parent.mkdir(exist_ok=True)
            marker_file.write_text(str(before), encoding="utf-8")
        lock.write_text("another", encoding="utf-8")
        assert jobs.run_due(data, job) is False
        jobs.catch_up(data, [job])
        assert backup.list_backups(data) == []
        assert jobs.failing(data, [job]) == []  # "not yet" is no failure
        old = time.time() - LOCK_STALE_SECONDS - 60
        os.utime(lock, (old, old))
        assert jobs.catch_up(data, [job]) == ["core.backup"]
        assert len(backup.list_backups(data)) == 1
        assert jobs.catch_up(data, [job]) == []


def test_a_night_that_met_a_backup_being_made_is_done_with_it(
    data: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    data.backup_enabled = True
    hour = (utcnow() - timedelta(hours=2)).astimezone(ZoneInfo(data.timezone)).hour
    monkeypatch.setattr(data, "backup_cron_hour", hour)
    job = scheduler.backup_job(data)
    assert job is not None
    with backup_lock(data):
        assert jobs.run_due(data, job) is False
    backup.create_backup(data)  # the other one came to its end
    assert jobs.catch_up(data, [job]) == ["core.backup"]
    assert len(backup.list_backups(data)) == 1
    assert jobs.failing(data, [job]) == [] and get_health(data).level == "ok"


def test_cli_restore_requires_yes(data: Settings, monkeypatch: pytest.MonkeyPatch) -> None:
    info = backup.create_backup(data)
    monkeypatch.setattr(cli, "get_settings", lambda: data)
    with pytest.raises(SystemExit, match="Stop the server"):
        cli.main(["backup", "restore", str(info.path)])
    assert not list(data.data_dir.glob("restore-previous-*"))


def test_cli_create_list_restore(
    data: Settings, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setattr(cli, "get_settings", lambda: data)
    cli.main(["backup", "create"])
    name = backup.list_backups(data)[0].name
    # The modules' hooks ran: the cloud module queued the zip for its next sync.
    spool = [p.read_text(encoding="utf-8") for p in (data.data_dir / "cloud" / "spool").iterdir()]
    assert spool == [f"backup\n{name}\n"]
    cli.main(["backup", "list"])
    assert name in capsys.readouterr().out
    cli.main(["backup", "restore", name, "--yes"])
    assert "Restored" in capsys.readouterr().out
    assert len(list(data.data_dir.glob("restore-previous-*"))) == 1


def test_a_restore_from_before_the_newest_log_is_recorded(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """The restored log lacks a column of today: the entry is written all the same, and
    the upgrade that follows gives it its class."""
    old = make_settings(tmp_path / "old")
    old.ensure_dirs()
    cfg = migrate.alembic_config(old)
    cfg.attributes["no_logging"] = True
    command.upgrade(cfg, "core_0015")
    monkeypatch.setattr(cli, "get_settings", lambda: old)
    name = backup.create_backup(old).name
    cli.main(["backup", "restore", name, "--yes"])
    assert "audit entry not written" not in capsys.readouterr().err
    command.upgrade(cfg, "heads")
    with closing(sqlite3.connect(old.data_dir / "scm.db")) as conn:
        rows = conn.execute("SELECT action, entity_id, summary, important FROM audit_log")
        assert rows.fetchall() == [("backup", name, "restored", 1)]
