"""Stored files follow the transaction of the row that names them.

* A save that fails leaves no file without a row (the upload was stored first).
* A replace that fails keeps the old file and leaves no new one.
* A rejected proposal's files go only once the rejection is committed.
* The success paths still clean up.

The commit is made to fail on purpose: the database refuses it (``before_commit``
raises), or the service raises after the file is stored, or the caller rolls back. The
disk is then read back through the storage of the test's own data directory.
"""

from __future__ import annotations

from collections.abc import Callable, Iterator
from contextlib import contextmanager
from typing import Any

import pytest
from fastapi.testclient import TestClient
from httpx import Response
from sqlalchemy import event
from sqlalchemy.orm import Session

from app.core.changes.service import ChangeRequestService
from app.core.config import Settings
from app.core.errors import ValidationFailed
from app.core.models import ChangeRequest, ChangeStatus
from app.core.rbac.service import PermissionService
from app.core.storage import LocalStorage, current_storage, new_key, put_for_row
from app.modules.athletes.service import AthleteService, PhotoUpload
from app.modules.insurance.service import insurance_service
from app.modules.medical.service import MedicalService
from tests.api.conftest_b import athlete
from tests.api.test_insurance import _policy
from tests.api.test_medical import URL as MEDICAL_URL
from tests.api.test_medical import _cert
from tests.api.test_savepoints import _request
from tests.api.test_shop_import import _png
from tests.conftest import Seed, club_day

TODAY = club_day()
PDF = b"%PDF-1.4\n1 0 obj<<>>endobj\ntrailer<<>>\n%%EOF\n"


def _on_disk(settings: Settings, seed: Seed, area: str) -> set[str]:
    """The keys stored under one area of the club."""
    folder = settings.uploads_dir / seed.club.id / area
    if not folder.is_dir():
        return set()
    return {f"{seed.club.id}/{area}/{p.name}" for p in folder.iterdir() if p.is_file()}


@pytest.fixture
def written(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    """The keys the code under test stored: proof that it got as far as the upload."""
    keys: list[str] = []
    real = LocalStorage.put

    def put(self: LocalStorage, key: str, data: bytes) -> None:
        keys.append(key)
        real(self, key, data)

    monkeypatch.setattr(LocalStorage, "put", put)
    return keys


@contextmanager
def _commit_refused() -> Iterator[None]:
    """Every commit inside the block fails, as when the database refuses it."""

    def refuse(_session: Session) -> None:
        raise RuntimeError("the database refused the commit")

    event.listen(Session, "before_commit", refuse)
    try:
        yield
    finally:
        event.remove(Session, "before_commit", refuse)


def _refused(send: Callable[[], Response]) -> None:
    """Send a request whose commit fails: the test client raises the server's error,
    or the application answers it with a 500."""
    try:
        r = send()
    except RuntimeError as e:
        assert "refused the commit" in str(e)
    else:
        assert r.status_code >= 500, r.text


def _form(png: bytes) -> dict[str, Any]:
    return {"file": ("scan.png", png, "image/png")}


# ---- athletes ---------------------------------------------------------------------------


def test_a_new_athlete_that_is_not_saved_leaves_no_photo_or_consent(
    admin_client: TestClient,
    seed: Seed,
    settings: Settings,
    written: list[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def refused(self: AthleteService, values: Any) -> Any:
        raise ValidationFailed({"last_name": "athletes.error.required"})

    monkeypatch.setattr(AthleteService, "create_from", refused)
    raw = {"last_name": "Новий", "first_name": "Тест", "birth_date": "1995-05-05"}
    with _request(seed) as (session, ctx):
        svc = AthleteService(session, ctx, PermissionService(session, ctx.actor), current_storage())
        with pytest.raises(ValidationFailed):
            svc.save(None, raw, photo=PhotoUpload(_png()), consent_doc=PDF)
    # The request ended without a commit.
    assert len(written) == 3
    assert _on_disk(settings, seed, "athletes") == set()
    assert _on_disk(settings, seed, "consents") == set()


def test_a_photo_replace_that_is_rolled_back_keeps_the_old_photo(
    admin_client: TestClient, seed: Seed, written: list[str]
) -> None:
    athlete_id = athlete(admin_client, "Фото", None)
    storage = current_storage()
    with _request(seed) as (session, ctx):
        svc = AthleteService(session, ctx, PermissionService(session, ctx.actor), storage)
        person = svc.repo.get(athlete_id)
        svc.save(person, {}, photo=PhotoUpload(_png((200, 30, 30))))
        session.commit()
        old = [person.photo_key, person.photo_thumb_key]
        written.clear()

        svc.save(person, {}, photo=PhotoUpload(_png((30, 200, 30))))
        new = list(written)
        session.rollback()
        assert [person.photo_key, person.photo_thumb_key] == old
        assert [storage.exists(str(k)) for k in old] == [True, True]
        assert len(new) == 2 and [storage.exists(k) for k in new] == [False, False]


def test_a_rejection_that_is_not_committed_keeps_the_proposals_files(
    admin_client: TestClient, seed: Seed
) -> None:
    athlete_id = athlete(admin_client, "Пропозиція", None)
    storage = current_storage()
    with _request(seed) as (session, ctx):
        keys = [new_key(seed.club.id, "athletes", "jpg") for _ in range(2)]
        for key in keys:
            put_for_row(session, storage, key, _png())
        keys.append(new_key(seed.club.id, "consents", "pdf"))
        put_for_row(session, storage, keys[2], PDF)
        changes = ChangeRequestService(session, ctx)
        cr = changes.propose(
            "athlete",
            "update",
            {"photo": {"full": keys[0], "thumb": keys[1]}, "consent_doc": keys[2]},
            before={"photo": None, "consent_doc": None},
            entity_id=athlete_id,
        )
        session.commit()
        assert [storage.exists(k) for k in keys] == [True, True, True]

        with _commit_refused(), pytest.raises(RuntimeError):
            changes.reject(cr.id)
        session.rollback()
        assert session.get(ChangeRequest, cr.id).status == ChangeStatus.PENDING.value  # type: ignore[union-attr]
        assert [storage.exists(k) for k in keys] == [True, True, True]

        changes.reject(cr.id)
        assert [storage.exists(k) for k in keys] == [False, False, False]


# ---- medical ----------------------------------------------------------------------------


def test_a_certificate_that_is_not_saved_leaves_no_scan(
    admin_client: TestClient, seed: Seed, settings: Settings, written: list[str]
) -> None:
    athlete_id = athlete(admin_client, "Довідка", None)
    data = {"athlete_id": athlete_id, "issued_on": TODAY.isoformat(), "valid_until": "2099-01-01"}
    with _commit_refused():
        _refused(lambda: admin_client.post(MEDICAL_URL, data=data, files=_form(_png())))
    assert len(written) == 1
    assert _on_disk(settings, seed, "medical") == set()
    assert admin_client.get(f"/api/v1/medical/athletes/{athlete_id}").json() == []


def test_a_scan_replace_that_fails_keeps_the_old_scan(
    admin_client: TestClient, seed: Seed, settings: Settings, written: list[str]
) -> None:
    athlete_id = athlete(admin_client, "Заміна", None)
    cert = _cert(
        admin_client, athlete_id, TODAY.replace(year=TODAY.year + 1), file=_form(_png())["file"]
    )
    old = _on_disk(settings, seed, "medical")
    assert len(old) == 1
    written.clear()

    url = f"{MEDICAL_URL}/{cert['id']}"
    with _commit_refused():
        _refused(lambda: admin_client.patch(url, data={}, files=_form(_png((30, 30, 200)))))
    assert len(written) == 1
    assert _on_disk(settings, seed, "medical") == old  # the old one stays, no new one

    r = admin_client.patch(url, data={}, files=_form(_png((30, 200, 30))))
    assert r.status_code == 200, r.text
    now = _on_disk(settings, seed, "medical")
    assert len(now) == 1 and now != old  # replaced: the old one went with the commit


def test_a_rejected_scan_proposal_waits_for_the_commit(
    admin_client: TestClient, seed: Seed, settings: Settings
) -> None:
    athlete_id = athlete(admin_client, "Скан", None)
    with _request(seed) as (session, ctx):
        svc = MedicalService(session, ctx, PermissionService(session, ctx.actor), current_storage())
        key = svc.store_file(_png())
        changes = ChangeRequestService(session, ctx)
        cr = changes.propose(
            "medical_certificate",
            "create",
            {
                "athlete_id": athlete_id,
                "issued_on": TODAY.isoformat(),
                "valid_until": "2099-01-01",
                "file_key": key,
            },
        )
        session.commit()
        with _commit_refused(), pytest.raises(RuntimeError):
            changes.reject(cr.id)
        session.rollback()
        assert _on_disk(settings, seed, "medical") == {key}
        changes.reject(cr.id)
        assert _on_disk(settings, seed, "medical") == set()


# ---- insurance --------------------------------------------------------------------------


def test_a_scan_that_is_not_saved_leaves_no_file(
    admin_client: TestClient, seed: Seed, settings: Settings, written: list[str]
) -> None:
    athlete_id = athlete(admin_client, "Поліс", None)
    policy = _policy(admin_client, athlete_id)
    url = f"/api/v1/athletes/{athlete_id}/insurance/{policy['id']}/scan"
    with _commit_refused():
        _refused(lambda: admin_client.put(url, files=_form(_png())))
    assert len(written) == 1
    assert _on_disk(settings, seed, "insurance") == set()

    r = admin_client.put(url, files=_form(_png()))
    assert r.status_code == 200, r.text
    assert len(_on_disk(settings, seed, "insurance")) == 1


def test_a_scan_attached_and_rolled_back_by_the_caller_goes(
    admin_client: TestClient, seed: Seed
) -> None:
    athlete_id = athlete(admin_client, "Відкат", None)
    policy = _policy(admin_client, athlete_id)
    storage = current_storage()
    with _request(seed) as (session, ctx):
        svc = insurance_service(session, ctx)
        obj = svc.get(policy["id"], svc.athlete(athlete_id))
        svc.attach_scan(obj, PDF, storage, max_mb=15)
        key = str(obj.scan_key)
        assert storage.exists(key)
        session.rollback()
        assert not storage.exists(key)


# ---- the user's own profile ---------------------------------------------------------------


def test_a_profile_photo_replace_that_fails_keeps_the_old_photo(
    admin_client: TestClient, seed: Seed, settings: Settings, written: list[str]
) -> None:
    url = "/api/v1/profiles/me/photo"
    r = admin_client.put(url, files={"file": ("me.png", _png(), "image/png")})
    assert r.status_code == 200, r.text
    old = _on_disk(settings, seed, "profiles")
    assert len(old) == 2
    written.clear()

    with _commit_refused():
        _refused(
            lambda: admin_client.put(url, files={"file": ("me.png", _png((9, 9, 9)), "image/png")})
        )
    assert len(written) == 2
    assert _on_disk(settings, seed, "profiles") == old
