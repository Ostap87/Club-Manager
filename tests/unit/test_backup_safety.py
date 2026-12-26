"""What a restore refuses before it touches anything (a backup of a newer version, a
database somebody has open) and what the retention never deletes (the file just written,
also when the clock of the computer is behind)."""

from __future__ import annotations

import json
import sqlite3
import zipfile
from contextlib import closing
from datetime import UTC, datetime
from pathlib import Path

import pytest

from app import cli
from app.core import backup
from app.core.backup import mirror, service
from app.core.config import Settings
from app.core.version import APP_VERSION

pytestmark = pytest.mark.sqlite_only("the built-in backups are of SQLite; PostgreSQL has pg_dump")


@pytest.fixture
def data(settings: Settings) -> Settings:
    settings.ensure_dirs()
    with closing(sqlite3.connect(settings.data_dir / "scm.db")) as conn, conn:
        conn.execute("CREATE TABLE backup_marker (value TEXT)")
        conn.execute("INSERT INTO backup_marker VALUES ('live')")
    (settings.uploads_dir / "doc.pdf").write_bytes(b"%PDF-live")
    return settings


def marker(settings: Settings) -> list[str]:
    with closing(sqlite3.connect(settings.data_dir / "scm.db")) as conn, conn:
        return [r[0] for r in conn.execute("SELECT value FROM backup_marker")]


def untouched(settings: Settings) -> None:
    """The live data is as it was and a refused restore left no folder of its own."""
    assert marker(settings) == ["live"]
    assert (settings.uploads_dir / "doc.pdf").read_bytes() == b"%PDF-live"
    assert not list(settings.data_dir.glob("restore-previous-*"))
    assert not list(settings.data_dir.glob(".restore-tmp-*"))
    assert not list(settings.data_dir.glob(".check-tmp-*"))


def rewritten(
    source: Path, target: Path, *, manifest: dict[str, object], revision: str | None = None
) -> Path:
    """The backup ``source`` with a changed manifest, and with ``revision`` in place of
    the core's revision in its database."""
    work = target.parent / (target.name + ".work")
    work.mkdir()
    with zipfile.ZipFile(source) as zf:
        zf.extractall(work)
    if revision is not None:
        with closing(sqlite3.connect(work / "scm.db")) as conn, conn:
            conn.execute(
                "UPDATE alembic_version SET version_num = ? WHERE version_num LIKE 'core%'",
                (revision,),
            )
    stored = json.loads((work / "manifest.json").read_text(encoding="utf-8"))
    stored.update(manifest)
    for key in [k for k, v in stored.items() if v is None]:
        del stored[key]
    with zipfile.ZipFile(target, "w") as zf:
        zf.write(work / "scm.db", "scm.db")
        zf.writestr("manifest.json", json.dumps(stored))
    return target


# ---- a backup of a newer version ----------------------------------------------------------


def newer_backup(data: Settings, tmp_path: Path) -> Path:
    info = backup.create_backup(data)
    return rewritten(
        info.path,
        tmp_path / "scm-backup-20990101-000000.zip",
        manifest={"app_version": "9.9.9", "alembic_revisions": ["core_9999_future"]},
        revision="core_9999_future",
    )


def test_installed_code_knows_its_own_revisions(data: Settings) -> None:
    info = backup.create_backup(data)
    stored = backup.verify_backup(info.path, settings=data)["alembic_revisions"]
    assert stored and set(stored) <= service.known_revisions()
    assert "core_9999_future" not in service.known_revisions()


def test_restore_refuses_a_backup_of_a_newer_version(data: Settings, tmp_path: Path) -> None:
    newer = newer_backup(data, tmp_path)
    with pytest.raises(backup.BackupFromNewerVersion) as refused:
        backup.restore_backup(data, newer)
    text = str(refused.value)
    assert "9.9.9" in text and APP_VERSION in text and "Update the program first" in text
    untouched(data)


def test_check_and_restore_commands_refuse_a_newer_backup(
    data: Settings, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    newer = newer_backup(data, tmp_path)
    monkeypatch.setattr(cli, "get_settings", lambda: data)
    for command in (["backup", "check", str(newer)], ["backup", "restore", str(newer), "--yes"]):
        with pytest.raises(SystemExit, match=r"9\.9\.9.*Update the program first"):
            cli.main(command)
    untouched(data)


def test_revisions_in_the_database_count_when_the_manifest_is_silent(
    data: Settings, tmp_path: Path
) -> None:
    """The manifest names no revisions, the database inside is of a newer version."""
    info = backup.create_backup(data)
    newer = rewritten(
        info.path,
        tmp_path / "scm-backup-20990101-000000.zip",
        manifest={"app_version": "9.9.9", "alembic_revisions": None},
        revision="core_9999_future",
    )
    with pytest.raises(backup.BackupFromNewerVersion, match=r"9\.9\.9"):
        backup.restore_backup(data, newer)
    untouched(data)


def test_backup_of_an_older_version_or_without_revisions_is_restored(
    data: Settings, tmp_path: Path
) -> None:
    info = backup.create_backup(data)
    with closing(sqlite3.connect(data.data_dir / "scm.db")) as conn, conn:
        conn.execute("UPDATE backup_marker SET value = 'changed'")
    older = rewritten(
        info.path,
        tmp_path / "scm-backup-20200101-000000.zip",
        manifest={"app_version": "1.0.0", "alembic_revisions": ["core_0001"]},
        revision="core_0001",
    )
    backup.restore_backup(data, older)
    assert marker(data) == ["live"]
    with closing(sqlite3.connect(data.data_dir / "scm.db")) as conn, conn:
        conn.execute("UPDATE backup_marker SET value = 'changed'")
    very_old = rewritten(
        info.path,
        tmp_path / "scm-backup-20190101-000000.zip",
        manifest={"app_version": None, "alembic_revisions": None},
    )
    with closing(sqlite3.connect(tmp_path / "plain.db")) as conn, conn:
        conn.execute("CREATE TABLE backup_marker (value TEXT)")  # no table of revisions
        conn.execute("INSERT INTO backup_marker VALUES ('ancient')")
    with zipfile.ZipFile(very_old, "w") as zf:
        zf.write(tmp_path / "plain.db", "scm.db")
        zf.writestr("manifest.json", json.dumps({"format_version": 1}))
    backup.restore_backup(data, very_old)
    assert marker(data) == ["ancient"]


# ---- the clock of the computer is behind --------------------------------------------------

PAST = datetime(2021, 1, 1, 3, 0, tzinfo=UTC)


def test_backup_made_with_the_clock_behind_is_kept_and_the_health_warns(
    data: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    data.backup_retention_count = 3
    earlier = [backup.create_backup(data).name for _ in range(3)]
    with monkeypatch.context() as clock:
        # The computer starts with its clock reset (an empty battery) and no network yet.
        clock.setattr(service, "_utcnow", lambda: PAST)
        info = backup.create_backup(data)
        assert info.name == "scm-backup-20210101-030000.zip" and info.path.is_file()
        names = [b.name for b in backup.list_backups(data)]
        assert sorted(names) == sorted([*earlier, info.name])
        health = backup.get_health(data, now=PAST)
        assert (health.level, health.note) == ("warn", "clock")
        assert health.status is not None and health.status["file"] == info.name
        # Another night with the same clock: the new one stays, the one before it goes.
        second = backup.create_backup(data)
        names = [b.name for b in backup.list_backups(data)]
        assert sorted(names) == sorted([*earlier, second.name])
        assert backup.get_health(data, now=PAST).note == "clock"
        # Whoever applies the retention again leaves the last backup alone.
        assert backup.apply_retention(data) == []
        assert second.path.is_file()
    # The clock is right again: the next backup is the newest and the warning goes.
    info = backup.create_backup(data)
    health = backup.get_health(data)
    assert (health.level, health.note) == ("ok", None)
    assert [b.name for b in backup.list_backups(data)] == [info.name, *sorted(earlier)[:0:-1]]


def test_backups_of_one_second_are_no_sign_of_a_wrong_clock(data: Settings) -> None:
    """Names of one second are moved a second on each; a later one may sort before them."""
    data.backup_retention_count = 2
    for _ in range(4):
        info = backup.create_backup(data)
        assert info.path.is_file()
        assert backup.get_health(data).level == "ok"


def test_ok_is_written_only_when_the_file_is_there(
    data: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    def all_gone(settings: Settings, protect: str | None = None) -> list[str]:
        for item in backup.list_backups(settings):
            item.path.unlink()
        return []

    monkeypatch.setattr(service, "apply_retention", all_gone)
    with pytest.raises(backup.BackupError, match="not found after"):
        backup.create_backup(data)
    status = backup.read_status(data)
    assert status is not None and status["ok"] is False and status["file"] is None
    assert backup.get_health(data).level == "error"


def test_second_place_keeps_the_backup_just_written(data: Settings, tmp_path: Path) -> None:
    folder = tmp_path / "disk" / "backups"
    folder.mkdir(parents=True)
    names = [f"scm-backup-2026010{i}-030000.zip" for i in range(1, 5)]
    for name in [*names, "scm-backup-20210101-030000.zip"]:
        (folder / name).write_bytes(b"zip")
    mirror._prune(folder, 2, protect={"scm-backup-20210101-030000.zip"})
    assert sorted(p.name for p in folder.iterdir()) == [
        "scm-backup-20210101-030000.zip",
        *names[2:],
    ]
    mirror._prune(folder, 2)
    assert sorted(p.name for p in folder.iterdir()) == names[2:]


# ---- somebody has the database open -------------------------------------------------------


def test_restore_refuses_while_the_database_is_open_elsewhere(data: Settings) -> None:
    info = backup.create_backup(data)
    with closing(sqlite3.connect(data.data_dir / "scm.db")) as live:  # "the server runs"
        live.execute("PRAGMA journal_mode=WAL")
        live.execute("INSERT INTO backup_marker VALUES ('written by the server')")
        live.commit()
        live.execute("DELETE FROM backup_marker WHERE value != 'live'")
        live.commit()
        with pytest.raises(backup.BackupError, match="Stop the program first"):
            backup.restore_backup(data, info.path)
        # The server goes on writing into the same database, not into a folder set aside.
        live.execute("UPDATE backup_marker SET value = 'live'")
        live.commit()
        assert (data.data_dir / "scm.db").is_file()
        assert not list(data.data_dir.glob("restore-previous-*"))
        assert not list(data.data_dir.glob(".restore-tmp-*"))
    untouched(data)
    previous = backup.restore_backup(data, info.path)  # the server is stopped
    assert (previous / "scm.db").is_file()


def test_restore_command_names_the_running_program(
    data: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    info = backup.create_backup(data)
    monkeypatch.setattr(cli, "get_settings", lambda: data)
    with closing(sqlite3.connect(data.data_dir / "scm.db")) as live:
        live.execute("PRAGMA journal_mode=WAL")
        live.execute("SELECT count(*) FROM backup_marker").fetchall()  # it only reads
        with pytest.raises(SystemExit, match="Stop the program first"):
            cli.main(["backup", "restore", info.name, "--yes"])
    untouched(data)


def test_a_database_that_is_not_one_can_still_be_replaced(data: Settings) -> None:
    """The reason for a restore may be a broken database: it is set aside as it is."""
    info = backup.create_backup(data)
    (data.data_dir / "scm.db").write_bytes(b"this is not sqlite" * 300)
    previous = backup.restore_backup(data, info.path)
    assert marker(data) == ["live"]
    assert (previous / "scm.db").read_bytes().startswith(b"this is not sqlite")


# ---- the live database is damaged ----------------------------------------------------------


def damage(settings: Settings) -> None:
    """Every second page behind the first ones is overwritten: SQLite still opens the file."""
    path = settings.data_dir / "scm.db"
    with closing(sqlite3.connect(path)) as conn, conn:
        conn.execute("CREATE TABLE filler (value TEXT)")
        conn.executemany("INSERT INTO filler VALUES (?)", [("x" * 500,)] * 400)
        size = conn.execute("PRAGMA page_size").fetchone()[0]
    pages = path.stat().st_size // size
    with path.open("r+b") as fh:
        for page in range(pages - 40, pages, 2):
            fh.seek(page * size)
            fh.write(b"\x5a" * size)


@pytest.mark.parametrize("how", ["pages", "beginning"])
def test_a_damaged_database_costs_no_good_backup(
    data: Settings, monkeypatch: pytest.MonkeyPatch, how: str
) -> None:
    data.backup_retention_count = 2
    good = [backup.create_backup(data).name for _ in range(2)]
    if how == "pages":
        damage(data)
    else:
        (data.data_dir / "scm.db").write_bytes(b"this is not sqlite" * 300)
    for _night in range(3):
        with pytest.raises(backup.DatabaseDamaged, match="integrity check"):
            backup.create_backup(data)
    assert sorted(b.name for b in backup.list_backups(data)) == sorted(good)
    assert not list(data.backups_dir.glob("*.part"))
    health = backup.get_health(data)
    assert (health.level, health.note) == ("error", "damaged")
    assert health.status is not None and health.status["last_success_file"] == good[-1]
    # update.cmd begins with this command: it ends with an error and says why.
    monkeypatch.setattr(cli, "get_settings", lambda: data)
    with pytest.raises(SystemExit, match="The database is damaged"):
        cli.main(["backup", "create"])
    # The way out stays open: the last good backup goes over the damaged database.
    backup.restore_backup(data, data.backups_dir / good[-1])
    assert marker(data) == ["live"]
    health = backup.get_health(data)  # and nothing says "damaged" any more
    assert (health.level, health.note) == ("ok", None)
    assert health.status is not None and health.status["file"] == good[-1]
    backup.create_backup(data)
    assert (backup.get_health(data).level, backup.get_health(data).note) == ("ok", None)


def test_a_full_disk_is_not_called_a_damaged_database(
    data: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    def full(_conn: sqlite3.Connection) -> bool:
        error = sqlite3.OperationalError("database or disk is full")
        error.sqlite_errorcode = sqlite3.SQLITE_FULL
        raise error

    monkeypatch.setattr(service, "_is_whole", full)
    with pytest.raises(backup.BackupError) as caught:
        backup.create_backup(data)
    assert not isinstance(caught.value, backup.DatabaseDamaged)
    assert backup.get_health(data).note is None


def test_a_restore_that_fails_while_moving_leaves_no_folder(
    data: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    info = backup.create_backup(data)
    real = service.shutil.move

    def held(src: str, dst: str) -> str:
        if Path(src).name == "uploads" and "restore-previous-" in dst:
            raise PermissionError("in use")
        return str(real(src, dst))

    monkeypatch.setattr(service.shutil, "move", held)
    with pytest.raises(backup.BackupError, match="Stop the program first"):
        backup.restore_backup(data, info.path)
    monkeypatch.undo()
    untouched(data)
