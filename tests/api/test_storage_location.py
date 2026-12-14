"""Where the data is stored: the second copy of backups in a folder the owner chooses."""

from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.backup import mirror
from app.core.config import Settings
from app.core.models import AuditLog, Club, Role
from tests.conftest import Seed, add_user, page_csrf, web_login

URL = "/api/v1/admin/storage-location"
PAGE = "/setup/storage"
FOLDER = "Test Club \u2014 Sport Club Manager"


@pytest.fixture
def club_admin_client(app: FastAPI, db: Session, seed: Seed) -> Iterator[TestClient]:
    """An admin of the club who is not the installation's owner."""
    add_user(db, seed.club, "clubadmin", "Club-Admin-Pass-2026!", Role.ADMIN)
    with TestClient(app) as c:
        web_login(c, "clubadmin", "Club-Admin-Pass-2026!")
        yield c


def _backup(client: TestClient) -> str:
    r = client.post("/api/v1/admin/backups")
    assert r.status_code == 201, r.text
    return str(r.json()["name"])


def _put(client: TestClient, place: str, expect: int = 200) -> dict:
    r = client.put(URL, json={"mirror_dir": place})
    assert r.status_code == expect, r.text
    return dict(r.json())


def test_folder_name() -> None:
    assert mirror.folder_name("Garda") == "Garda \u2014 Sport Club Manager"
    assert (
        mirror.folder_name(' Клуб: "Гарда" / Київ? ') == "Клуб Гарда Київ \u2014 Sport Club Manager"
    )
    assert mirror.folder_name("...") == "Sport Club Manager"
    assert mirror.folder_name("x" * 300).startswith("x" * 80 + " \u2014")


def test_second_copy_follows_every_backup(
    admin_client: TestClient, settings: Settings, db: Session, seed: Seed, tmp_path: Path
) -> None:
    club = db.get(Club, seed.club.id)
    assert club is not None
    club.name = "Test Club"
    db.commit()
    state = admin_client.get(URL).json()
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
    target = disk / FOLDER / "backups"
    assert (state["answered"], state["mirror_dir"]) == (True, str(disk))
    assert state["folder"] == str(disk / FOLDER)
    # What there already was is copied at once; every new backup follows.
    assert [p.name for p in target.iterdir()] == [first] and state["copies"] == 1
    assert state["last_copy_at"] is not None and state["last_error"] is None
    second = _backup(admin_client)
    assert sorted(p.name for p in target.iterdir()) == sorted([first, second])
    local = settings.backups_dir / second
    assert (target / second).read_bytes() == local.read_bytes()
    assert not list(target.glob("*.part"))
    changed = db.scalars(select(AuditLog).where(AuditLog.action == "storage_location")).all()
    assert [a.changes for a in changed] == [{"mirror_dir": [None, str(disk)]}]

    # A copy lost from the second place comes back with "copy now".
    (target / first).unlink()
    r = admin_client.post(URL + "/copy")
    assert r.status_code == 200 and r.json()["copies"] == 2
    assert (target / first).is_file()

    # The page shows the place, the folder and offers nothing to skip any more.
    html = admin_client.get(PAGE).text
    assert 'data-storage-copy="on"' in html and str(disk / FOLDER) in html
    assert "data-storage-skip" not in html and str(settings.data_dir.resolve()) in html

    # Switched off: the files stay where they are, new backups are not copied.
    state = _put(admin_client, "")
    assert (state["mirror_dir"], state["folder"], state["answered"]) == (None, None, True)
    _backup(admin_client)
    assert len(list(target.iterdir())) == 2
    assert admin_client.post(URL + "/copy").status_code == 409


def test_retention_and_a_place_that_went_away(
    admin_client: TestClient, settings: Settings, db: Session, tmp_path: Path
) -> None:
    disk = tmp_path / "usb"
    disk.mkdir()
    _put(admin_client, str(disk))
    club = mirror.primary_club(db)
    assert club is not None
    target = mirror.target_dir(club, str(disk)) / "backups"
    names = [f"scm-backup-2026010{i}-030000.zip" for i in range(1, 6)]
    for name in names:
        (settings.backups_dir / name).write_bytes(b"zip")
    stranger = target / "notes.txt"
    stranger.write_text("mine", encoding="utf-8")
    settings.backup_retention_count = 3
    assert mirror.mirror_all(settings) == 5
    # As many as are kept locally, the newest; other people's files are not touched.
    assert sorted(p.name for p in target.iterdir()) == sorted([*names[2:], "notes.txt"])

    # The disk is unplugged: the backup itself still succeeds, the page reports the copy.
    for p in target.iterdir():
        p.unlink()
    target.rmdir()
    target.parent.rmdir()
    disk.rmdir()
    disk.write_text("now a file, so nothing can be created inside", encoding="utf-8")
    name = _backup(admin_client)
    assert (settings.backups_dir / name).is_file()
    state = admin_client.get(URL).json()
    assert state["last_error"] and state["copies"] == 0
    assert 'data-storage-copy="error"' in admin_client.get(PAGE).text
    r = admin_client.post(PAGE, data={"action": "copy"}, follow_redirects=False)
    assert r.status_code == 303


def test_what_is_refused(admin_client: TestClient, settings: Settings, tmp_path: Path) -> None:
    def error(place: str) -> str:
        return str(_put(admin_client, place, 422)["detail"]["errors"]["mirror_dir"])

    assert error("backup") == "setup.storage.error.relative"
    assert error(str(tmp_path / "nowhere")) == "setup.storage.error.missing"
    a_file = tmp_path / "file.txt"
    a_file.write_text("x", encoding="utf-8")
    assert error(str(a_file)) == "setup.storage.error.missing"
    assert error(str(settings.data_dir)) == "setup.storage.error.inside_data"
    assert error(str(settings.data_dir / "uploads")) == "setup.storage.error.inside_data"
    assert error("x" * 501) == "setup.storage.error.empty"
    assert admin_client.get(URL).json()["answered"] is False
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
    db.expire_all()
    chosen = mirror.choice(mirror.primary_club(db))
    assert (chosen.step, chosen.mirror_dir) == ("done", str(place))


def test_only_the_owner_decides(
    app: FastAPI, coach_client: TestClient, club_admin_client: TestClient, tmp_path: Path
) -> None:
    for client in (coach_client, club_admin_client):
        assert client.get(PAGE).status_code == 403
        assert client.get(URL).status_code == 403
        assert client.put(URL, json={"mirror_dir": str(tmp_path)}).status_code == 403
        assert client.post(URL + "/copy").status_code == 403
        assert (
            client.post(PAGE, data={"action": "save", "mirror_dir": str(tmp_path)}).status_code
            == 403
        )
    assert [p.name for p in tmp_path.iterdir()] == ["data"]  # nothing was created
    # Another administrator does not get the step or the link either.
    assert 'href="/setup/storage"' not in club_admin_client.get("/").text
    assert "data-storage-location-link" not in club_admin_client.get("/admin/storage").text
    with TestClient(app) as guest:
        assert guest.get(PAGE, follow_redirects=False).status_code in (303, 401)
        token = page_csrf(guest)
        r = guest.post(PAGE, data={"action": "skip", "csrf_token": token}, follow_redirects=False)
        assert r.status_code in (303, 401)
