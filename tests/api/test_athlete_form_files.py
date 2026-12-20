"""The athlete form keeps the chosen photo and consent scan when it comes back with errors
(``app.core.storage.held``): kept for the same user and club only, saved on the next
submit, then removed; an unknown, foreign or expired token is ignored."""

from __future__ import annotations

import errno
import io
import os
import re
import time
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from PIL import Image
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.config import Settings
from app.core.storage import held as held_files
from app.modules.athletes.models import Athlete
from tests.api.test_admin import set_level
from tests.api.test_athletes import ADULT
from tests.api.test_member_clubs import _club
from tests.conftest import Seed

HELD = re.compile(r'name="photo_held" value="([^"]+)"')
DOC_HELD = re.compile(r'name="consent_doc_held" value="([^"]+)"')


def _jpeg_with_exif() -> bytes:
    exif = Image.Exif()
    exif[0x010F] = "SecretCam"  # Make
    buf = io.BytesIO()
    Image.new("RGB", (400, 300), (30, 120, 200)).save(buf, "JPEG", exif=exif.tobytes())
    return buf.getvalue()


def _png() -> bytes:
    buf = io.BytesIO()
    Image.new("RGB", (300, 200), (200, 30, 30)).save(buf, "PNG")
    return buf.getvalue()


def _held_files(settings: Settings) -> list[Path]:
    folder = settings.data_dir / held_files.HELD_DIR
    return sorted(folder.iterdir()) if folder.is_dir() else []


def _refused_create(client: TestClient) -> str:
    r = client.post(
        "/athletes/new",
        data={**ADULT, "last_name": ""},
        files={
            "photo": ("me.jpg", _jpeg_with_exif(), "image/jpeg"),
            "consent_doc": ("scan.png", _png(), "image/png"),
        },
    )
    assert r.status_code == 422, r.text
    return r.text


def test_photo_and_scan_are_kept_after_an_error_and_saved_next_time(
    admin_client: TestClient, db: Session, settings: Settings
) -> None:
    page = _refused_create(admin_client)
    photo_token = HELD.search(page)
    doc_token = DOC_HELD.search(page)
    assert photo_token and doc_token
    assert "data-photo-kept" in page and "data:image/jpeg;base64," in page
    kept = _held_files(settings)
    assert len(kept) == 2
    # Kept re-encoded, as a save would: no EXIF left on the disk.
    assert all(b"SecretCam" not in p.read_bytes() for p in kept)
    # Outside the uploads: not in backups, not copied to the cloud.
    assert not list(settings.uploads_dir.rglob("*.jpg"))

    r = admin_client.post(
        "/athletes/new",
        data={
            **ADULT,
            "photo_held": photo_token.group(1),
            "consent_doc_held": doc_token.group(1),
        },
        follow_redirects=False,
    )
    assert r.status_code == 303, r.text
    a = db.scalars(select(Athlete).where(Athlete.first_name == ADULT["first_name"])).one()
    assert a.photo_key and a.photo_thumb_key and a.consent_doc_key
    assert admin_client.get(f"/athletes/{a.id}/photo").status_code == 200
    assert _held_files(settings) == []  # released once saved


def test_a_kept_scan_left_unticked_is_not_saved(
    admin_client: TestClient, db: Session, settings: Settings
) -> None:
    page = _refused_create(admin_client)
    photo_token = HELD.search(page)
    assert photo_token
    r = admin_client.post(
        "/athletes/new",
        data={**ADULT, "photo_held": photo_token.group(1)},
        follow_redirects=False,
    )
    assert r.status_code == 303, r.text
    a = db.scalars(select(Athlete).where(Athlete.first_name == ADULT["first_name"])).one()
    assert a.photo_key and a.consent_doc_key is None


def test_a_bad_photo_is_not_kept_and_says_why(admin_client: TestClient, settings: Settings) -> None:
    r = admin_client.post(
        "/athletes/new",
        data={**ADULT, "last_name": ""},
        files={"photo": ("me.jpg", b"not a picture at all", "image/jpeg")},
    )
    assert r.status_code == 422
    assert not HELD.search(r.text)
    assert 'id="photo-error"' in r.text
    assert _held_files(settings) == []


def test_another_user_cannot_use_the_token(
    admin_client: TestClient,
    coach_client: TestClient,
    db: Session,
    seed: Seed,
    settings: Settings,
) -> None:
    club = _club(admin_client, "Home", [seed.coach.id])
    athlete = admin_client.post("/api/v1/athletes", json={**ADULT, "member_club": club}).json()
    set_level(admin_client, seed, "athlete.core", "write")
    token = HELD.search(_refused_create(admin_client))
    assert token

    r = coach_client.post(
        f"/athletes/{athlete['id']}/edit",
        data={**ADULT, "member_club": club, "photo_held": token.group(1)},
        follow_redirects=False,
    )
    assert r.status_code == 303, r.text
    db.expire_all()
    assert db.get(Athlete, athlete["id"]).photo_key is None  # type: ignore[union-attr]
    assert len(_held_files(settings)) == 2  # the admin's files are untouched


def test_token_is_bound_to_user_and_club_and_expires(settings: Settings) -> None:
    token = held_files.hold(settings, "CLUB1", "USER1", b"\xff\xd8 jpeg", "jpg")
    assert token
    data_dir = settings.data_dir
    assert held_files.held(data_dir, "CLUB1", "USER1", token) == (b"\xff\xd8 jpeg", "jpg")
    assert held_files.held(data_dir, "CLUB2", "USER1", token) is None
    assert held_files.held(data_dir, "CLUB1", "USER2", token) is None
    assert held_files.held(data_dir, "CLUB1", None, token) is None
    assert held_files.held(data_dir, "CLUB1", "USER1", "../../etc/passwd") is None
    assert held_files.held(data_dir, "CLUB1", "USER1", "x" * 30) is None
    # A foreign release does nothing; the file is still there.
    held_files.release(data_dir, "CLUB2", "USER1", token)
    assert held_files.held(data_dir, "CLUB1", "USER1", token) is not None

    old = time.time() - (held_files.HELD_HOURS * 3600 + 60)
    (path,) = _held_files(settings)
    os.utime(path, (old, old))
    assert held_files.held(data_dir, "CLUB1", "USER1", token) is None
    assert _held_files(settings) == []  # an expired file goes when asked for

    other = held_files.hold(settings, "CLUB1", "USER1", b"data", "jpg")
    assert other
    (path,) = _held_files(settings)
    os.utime(path, (old, old))
    assert held_files.purge_held(data_dir) == 1


def test_unknown_or_expired_token_is_ignored(
    admin_client: TestClient, db: Session, settings: Settings
) -> None:
    token = HELD.search(_refused_create(admin_client))
    assert token
    old = time.time() - (held_files.HELD_HOURS * 3600 + 60)
    for path in _held_files(settings):
        os.utime(path, (old, old))
    r = admin_client.post(
        "/athletes/new",
        data={**ADULT, "photo_held": token.group(1), "consent_doc_held": "nope"},
        follow_redirects=False,
    )
    assert r.status_code == 303, r.text
    a = db.scalars(select(Athlete).where(Athlete.first_name == ADULT["first_name"])).one()
    assert a.photo_key is None and a.consent_doc_key is None


def test_a_new_photo_replaces_the_kept_one_and_frees_it(
    admin_client: TestClient, db: Session, settings: Settings
) -> None:
    token = HELD.search(_refused_create(admin_client))
    assert token and len(_held_files(settings)) == 2
    r = admin_client.post(
        "/athletes/new",
        data={**ADULT, "photo_held": token.group(1)},
        files={"photo": ("new.png", _png(), "image/png")},
        follow_redirects=False,
    )
    assert r.status_code == 303, r.text
    a = db.scalars(select(Athlete).where(Athlete.first_name == ADULT["first_name"])).one()
    assert a.photo_key
    # The kept photo is gone; only the scan, not sent again, waits for its expiry.
    (left,) = _held_files(settings)
    assert token.group(1) not in left.name


def test_the_remove_photo_choice_survives_an_error(admin_client: TestClient, db: Session) -> None:
    r = admin_client.post(
        "/athletes/new",
        data=ADULT,
        files={"photo": ("me.png", _png(), "image/png")},
        follow_redirects=False,
    )
    assert r.status_code == 303, r.text
    a = db.scalars(select(Athlete).where(Athlete.first_name == ADULT["first_name"])).one()
    assert a.photo_key
    r = admin_client.post(
        f"/athletes/{a.id}/edit", data={**ADULT, "last_name": "", "photo_remove": "1"}
    )
    assert r.status_code == 422
    assert 'name="photo_remove" value="1"' in r.text
    assert re.search(r"photoCrop\([^)]*, true\)", r.text)
    r = admin_client.post(
        f"/athletes/{a.id}/edit",
        data={**ADULT, "photo_remove": "1"},
        follow_redirects=False,
    )
    assert r.status_code == 303, r.text
    db.expire_all()
    assert db.get(Athlete, a.id).photo_key is None  # type: ignore[union-attr]
    # Without the choice the page comes back as it was.
    r = admin_client.post(f"/athletes/{a.id}/edit", data={**ADULT, "last_name": ""})
    assert 'name="photo_remove" value=""' in r.text


def test_a_file_gone_meanwhile_does_not_break_holding(
    settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    first = held_files.hold(settings, "CLUB1", "USER1", b"one", "jpg")
    assert first
    real_stat = Path.stat

    def stat(self: Path, *args: object, **kwargs: object) -> os.stat_result:
        if first in self.name:  # removed by another request between listing and stat
            raise FileNotFoundError(errno.ENOENT, "gone", str(self))
        return real_stat(self, *args, **kwargs)  # type: ignore[arg-type]

    monkeypatch.setattr(Path, "stat", stat)
    assert held_files.hold(settings, "CLUB1", "USER1", b"two", "jpg")
