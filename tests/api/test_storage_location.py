"""Where the data is stored: the second copy of backups in a folder the owner chooses."""

from __future__ import annotations

import shutil
from collections.abc import Iterator
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core import backup
from app.core import db as core_db
from app.core.backup import mirror, service
from app.core.config import Settings
from app.core.models import AuditLog, Club, Role
from tests.api.conftest_b import enable_widgets
from tests.conftest import Seed, add_user, page_csrf, web_login

URL = "/api/v1/admin/storage-location"
PAGE = "/setup/storage"
DASH = "\u2014"


@pytest.fixture
def club_admin_client(app: FastAPI, db: Session, seed: Seed) -> Iterator[TestClient]:
    """An admin of the club who is not the installation's owner (reads the audit by
    default)."""
    add_user(db, seed.club, "clubadmin", "Club-Admin-Pass-2026!", Role.ADMIN)
    with TestClient(app) as c:
        web_login(c, "clubadmin", "Club-Admin-Pass-2026!")
        yield c


def _backup(client: TestClient) -> str:
    r = client.post("/api/v1/admin/backups")
    assert r.status_code == 201, r.text
    mirror.wait()  # the copy is made in the background
    return str(r.json()["name"])


def _put(client: TestClient, place: str, expect: int = 200) -> dict[str, Any]:
    r = client.put(URL, json={"mirror_dir": place})
    assert r.status_code == expect, r.text
    mirror.wait()
    return dict(r.json())


def _state(client: TestClient) -> dict[str, Any]:
    return dict(client.get(URL).json())


def _folder(disk: Path, seed: Seed) -> Path:
    return disk / f"{seed.club.name} {DASH} Sport Club Manager"


def test_folder_name() -> None:
    assert mirror.folder_name("Garda") == f"Garda {DASH} Sport Club Manager"
    odd = ' Клуб: "Гарда" / Київ? '
    assert mirror.folder_name(odd) == f"Клуб Гарда Київ {DASH} Sport Club Manager"
    assert mirror.folder_name("...") == "Sport Club Manager"
    assert mirror.folder_name("x" * 300).startswith("x" * 80 + f" {DASH}")


@pytest.mark.sqlite_only("the built-in backups are of SQLite; PostgreSQL has pg_dump")
def test_second_copy_follows_every_backup(
    admin_client: TestClient,
    settings: Settings,
    db: Session,
    seed: Seed,
    tmp_path: Path,
) -> None:
    state = _state(admin_client)
    assert state["data_dir"] == str(settings.data_dir.resolve())
    assert (state["answered"], state["mirror_dir"], state["folder"], state["copies"]) == (
        False,
        None,
        None,
        0,
    )
    first = _backup(admin_client)  # before a place is chosen: stays local only

    disk = tmp_path / "other-disk"
    disk.mkdir()
    state = _put(admin_client, f'  "{disk}" ')  # pasted with quotes and spaces
    target = _folder(disk, seed) / "backups"
    assert (state["answered"], state["mirror_dir"]) == (True, str(disk))
    assert state["folder"] == str(_folder(disk, seed))
    # What there already was is copied (in the background); every new backup follows.
    state = _state(admin_client)
    assert [p.name for p in target.iterdir()] == [first] and state["copies"] == 1
    assert state["last_copy_at"] is not None and state["last_error"] is None
    second = _backup(admin_client)
    assert sorted(p.name for p in target.iterdir()) == sorted([first, second])
    assert (target / second).read_bytes() == (settings.backups_dir / second).read_bytes()
    assert not list(target.glob("*.part"))

    # The audit says that a place was chosen, not where.
    rows = db.scalars(select(AuditLog).where(AuditLog.action == "storage_location")).all()
    assert [(a.summary, a.changes) for a in rows] == [("Second copy of backups: on", None)]
    audit = admin_client.get("/api/v1/admin/audit").text
    assert "storage_location" in audit and "other-disk" not in audit

    # A copy that is lost or cut short comes back with "copy now".
    (target / first).unlink()
    (target / second).write_bytes(b"")
    r = admin_client.post(URL + "/copy")
    assert r.status_code == 200
    mirror.wait()
    assert _state(admin_client)["copies"] == 2
    assert (target / second).stat().st_size == (settings.backups_dir / second).stat().st_size

    # The club is renamed: the folder made at the beginning stays the folder.
    club = db.get(Club, seed.club.id)
    assert club is not None
    club.name = "Renamed"
    db.commit()
    third = _backup(admin_client)
    assert (target / third).is_file() and [p.name for p in disk.iterdir()] == [target.parent.name]

    # The page shows the place, the folder and offers nothing to skip any more.
    html = admin_client.get(PAGE).text
    assert 'data-storage-copy="on"' in html and str(target.parent) in html
    assert "data-storage-skip" not in html and str(settings.data_dir.resolve()) in html

    # Switched off: the files stay where they are, new backups are not copied.
    state = _put(admin_client, "")
    assert (state["mirror_dir"], state["folder"], state["answered"]) == (None, None, True)
    _backup(admin_client)
    assert len(list(target.iterdir())) == 3
    assert admin_client.post(URL + "/copy").status_code == 409
    r = admin_client.post(PAGE, data={"action": "copy"}, follow_redirects=False)
    assert r.status_code == 303
    assert "Спершу вкажіть папку" in admin_client.get(PAGE).text


@pytest.mark.sqlite_only("the built-in backups are of SQLite; PostgreSQL has pg_dump")
def test_retention_leftovers_and_a_place_that_went_away(
    admin_client: TestClient, settings: Settings, seed: Seed, tmp_path: Path
) -> None:
    disk = tmp_path / "usb"
    disk.mkdir()
    _put(admin_client, str(disk))
    target = _folder(disk, seed) / "backups"
    names = [f"scm-backup-2026010{i}-030000.zip" for i in range(1, 6)]
    for name in names:
        (settings.backups_dir / name).write_bytes(b"zip")
    (target / "notes.txt").write_text("mine", encoding="utf-8")
    (target / (names[0] + ".part")).write_bytes(b"half")  # an interrupted copy
    settings.backup_retention_count = 3
    # Only what the retention keeps is copied; leftovers go, other people's files stay.
    assert mirror.mirror(settings, backup.list_backups(settings)) == 3
    assert sorted(p.name for p in target.iterdir()) == sorted([*names[2:], "notes.txt"])
    assert mirror.mirror(settings, backup.list_backups(settings)) == 0  # nothing new

    # The folder is gone (the disk is unplugged, the mount point is empty): the backup
    # itself succeeds, the folder is not made again somewhere else, the page reports it.
    shutil.rmtree(target.parent)
    name = _backup(admin_client)
    assert (settings.backups_dir / name).is_file()
    assert not target.parent.exists() and list(disk.iterdir()) == []
    state = _state(admin_client)
    assert state["last_error"] == "FileNotFoundError" and state["copies"] == 0
    assert 'data-storage-copy="error"' in admin_client.get(PAGE).text
    # Saving the path again makes the folder and brings the copies.
    _put(admin_client, str(disk))
    state = _state(admin_client)
    assert state["last_error"] is None and state["copies"] == 3


@pytest.mark.sqlite_only("the built-in backups are of SQLite; PostgreSQL has pg_dump")
def test_a_night_without_the_disk_leaves_no_gap(
    admin_client: TestClient, settings: Settings, seed: Seed, tmp_path: Path
) -> None:
    disk = tmp_path / "usb"
    disk.mkdir()
    _put(admin_client, str(disk))
    target = _folder(disk, seed) / "backups"
    first = _backup(admin_client)
    assert [p.name for p in target.iterdir()] == [first]
    # The disk is unplugged for one night.
    away = tmp_path / "unplugged"
    shutil.move(str(target.parent), str(away))
    second = _backup(admin_client)
    assert _state(admin_client)["last_error"] == "FileNotFoundError"
    # It is back the next night: that night's backup brings the missed one with it, and
    # only then is the error forgotten.
    shutil.move(str(away), str(target.parent))
    third = _backup(admin_client)
    state = _state(admin_client)
    assert state["last_error"] is None and state["copies"] == 3
    assert sorted(p.name for p in target.iterdir()) == sorted([first, second, third])
    for name in (first, second, third):
        assert (target / name).read_bytes() == (settings.backups_dir / name).read_bytes()


@pytest.mark.sqlite_only("the built-in backups are of SQLite; PostgreSQL has pg_dump")
def test_a_backup_made_with_the_clock_behind_stays_in_the_second_place(
    admin_client: TestClient,
    settings: Settings,
    seed: Seed,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    disk = tmp_path / "usb"
    disk.mkdir()
    _put(admin_client, str(disk))
    target = _folder(disk, seed) / "backups"
    settings.backup_retention_count = 2
    kept = [_backup(admin_client), _backup(admin_client)]
    monkeypatch.setattr(service, "_utcnow", lambda: datetime(2021, 1, 1, 3, 0, tzinfo=UTC))
    old = _backup(admin_client)
    assert old == "scm-backup-20210101-030000.zip"
    assert sorted(p.name for p in target.iterdir()) == sorted([*kept, old])
    # "Copy now" does not take it away either, and the page says what is wrong.
    assert admin_client.post(URL + "/copy").status_code == 200
    mirror.wait()
    assert (target / old).is_file()
    html = admin_client.get("/admin/backups").text
    assert "data-backup-clock" in html and "Перевірте годинник" in html
    assert "Давно не було копії" not in html
    enable_widgets(admin_client, "last_backup")
    home = admin_client.get("/").text
    assert "Перевірте годинник" in home and f"backups/{old}" in home
    monkeypatch.undo()
    newest = _backup(admin_client)
    assert sorted(p.name for p in target.iterdir()) == sorted([kept[1], newest])
    assert "data-backup-clock" not in admin_client.get("/admin/backups").text


def test_a_slow_copy_does_not_undo_what_the_owner_did_meanwhile(
    admin_client: TestClient,
    settings: Settings,
    db: Session,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    disk = tmp_path / "slow"
    disk.mkdir()
    _put(admin_client, str(disk))
    (settings.backups_dir / "scm-backup-20260101-030000.zip").write_bytes(b"zip")
    real = mirror._copy

    def slow(info: Any, folder: Path) -> None:
        # While the file is being copied the owner switches the copy off and hides the
        # first-steps checklist (the same JSON column).
        assert admin_client.put(URL, json={"mirror_dir": ""}).status_code == 200
        assert admin_client.post("/dashboard/first-steps/dismiss").status_code in (200, 303)
        real(info, folder)

    monkeypatch.setattr(mirror, "_copy", slow)
    assert mirror.mirror(settings, backup.list_backups(settings)) == 1
    state = _state(admin_client)
    assert (state["mirror_dir"], state["last_copy_at"]) == (None, None)
    db.expire_all()
    club = mirror.primary_club(db)
    assert club is not None and club.settings.get("onboarding_dismissed") is True


@pytest.mark.sqlite_only("the built-in backups are of SQLite; PostgreSQL has pg_dump")
def test_without_a_running_application(
    settings: Settings, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The CLI makes backups without the application's database object."""
    monkeypatch.setattr(core_db, "_db", None)
    settings.ensure_dirs()
    assert backup.create_backup(settings).path.is_file()  # no club, no place: fine
    assert backup.get_health(settings).level == "ok"

    disk = tmp_path / "cli-disk"
    disk.mkdir()
    with mirror.open_session(settings) as session:
        club = Club(name="CLI Club", slug="cli-club")
        session.add(club)
        session.flush()
        target = mirror.save_choice(settings, club, str(disk))
        session.commit()
    assert target is not None
    info = backup.create_backup(settings)  # copied in line: nothing runs in the background
    assert (target / "backups" / info.name).stat().st_size == info.size
    assert backup.get_health(settings).level == "ok"


def test_what_is_refused(admin_client: TestClient, settings: Settings, tmp_path: Path) -> None:
    def error(place: str) -> str:
        return str(_put(admin_client, place, 422)["detail"]["errors"]["mirror_dir"])

    assert error("backup") == "setup.storage.error.relative"
    assert error("~backup") == "setup.storage.error.relative"
    assert error(str(tmp_path / "nowhere")) == "setup.storage.error.missing"
    a_file = tmp_path / "file.txt"
    a_file.write_text("x", encoding="utf-8")
    assert error(str(a_file)) == "setup.storage.error.missing"
    assert error(str(settings.data_dir)) == "setup.storage.error.inside_data"
    assert error(str(settings.data_dir / "uploads")) == "setup.storage.error.inside_data"
    # Not among the application's own files either: "static" is served without login.
    assert error(str(mirror.APP_ROOT / "static")) == "setup.storage.error.inside_data"
    assert not list((mirror.APP_ROOT / "static").glob("*Sport Club Manager"))
    assert error("x" * 501) == "setup.storage.error.empty"
    assert _state(admin_client)["answered"] is False
    # The form says what is wrong and keeps what was typed.
    r = admin_client.post(PAGE, data={"action": "save", "mirror_dir": "backup"})
    assert r.status_code == 400 and 'value="backup"' in r.text and "Потрібен повний шлях" in r.text


def test_the_step_page_skip_and_first_steps(
    admin_client: TestClient, db: Session, tmp_path: Path
) -> None:
    home = admin_client.get("/").text
    assert "Де зберігаються дані" in home and 'href="/setup/storage"' in home
    html = admin_client.get(PAGE).text
    assert "data-storage-step" in html and 'data-storage-copy="off"' in html
    assert "data-storage-skip" in html
    assert 'href="/setup/storage"' in admin_client.get("/admin/backups").text
    assert "data-storage-location-link" in admin_client.get("/admin/storage").text

    r = admin_client.post(PAGE, data={"action": "skip"}, follow_redirects=False)
    assert r.status_code == 303 and r.headers["location"] == "/"
    db.expire_all()
    assert mirror.choice(mirror.primary_club(db)).step == "skipped"
    assert "data-storage-skip" not in admin_client.get(PAGE).text
    # The form: a place saved after skipping counts as answered with a place.
    place = tmp_path / "nas"
    place.mkdir()
    r = admin_client.post(
        PAGE, data={"action": "save", "mirror_dir": str(place)}, follow_redirects=False
    )
    assert r.status_code == 303 and r.headers["location"] == PAGE
    mirror.wait()
    db.expire_all()
    chosen = mirror.choice(mirror.primary_club(db))
    assert (chosen.step, chosen.mirror_dir) == ("done", str(place))
    assert "копіюються туди у фоні" in admin_client.get(PAGE).text


def test_only_the_owner_decides(
    app: FastAPI, coach_client: TestClient, club_admin_client: TestClient, tmp_path: Path
) -> None:
    form = {"action": "save", "mirror_dir": str(tmp_path)}
    for client in (coach_client, club_admin_client):
        assert client.get(PAGE).status_code == 403
        assert client.get(URL).status_code == 403
        assert client.put(URL, json={"mirror_dir": str(tmp_path)}).status_code == 403
        assert client.post(URL + "/copy").status_code == 403
        assert client.post(PAGE, data=form).status_code == 403
    assert [p.name for p in tmp_path.iterdir()] == ["data"]  # nothing was created
    # Another administrator does not get the step or the link either.
    assert 'href="/setup/storage"' not in club_admin_client.get("/").text
    assert "data-storage-location-link" not in club_admin_client.get("/admin/storage").text
    with TestClient(app) as guest:
        assert guest.get(PAGE, follow_redirects=False).status_code in (303, 401)
        token = page_csrf(guest)
        r = guest.post(PAGE, data={"action": "skip", "csrf_token": token}, follow_redirects=False)
        assert r.status_code in (303, 401)
