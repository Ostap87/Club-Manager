"""The key of the encrypted cloud copies: who sees it, the proof that it was saved, the row
on «Потребує уваги», and a new computer that opens the old copies with the saved key."""

from __future__ import annotations

import logging
from collections.abc import Iterator
from datetime import timedelta
from pathlib import Path

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import select, update
from sqlalchemy.orm import Session

from app.core.backup import create_backup, keys, mirror
from app.core.backup.keys import BackupKey
from app.core.config import Settings
from app.core.db import utcnow
from app.core.models import AuditLog, Role, UserSession
from app.core.storage import current_storage, storage_settings
from app.modules.cloud import __main__ as cli
from app.modules.cloud import crypto, service, sync
from app.modules.cloud.models import CloudAccount, CloudObject, CloudSettings
from tests.api.conftest_b import athlete, club
from tests.api.test_admin_rights import RIGHTS
from tests.api.test_attention import _of
from tests.api.test_cloud import (  # noqa: F401 - ``fake`` is a fixture
    _cert,
    _connect,
    _key_of,
    _objects,
    _settings,
    fake,
)
from tests.api.test_cloud_fake_google import FakeGoogle
from tests.conftest import ADMIN_PASSWORD, Seed, add_user, page_csrf, web_login

PAGE = "/admin/cloud/key"
API = "/api/v1/cloud/key"
SOURCE = "cloud.key"
ENV = "SCM_CLOUD_ENCRYPTION_KEY"
sqlite_backups = pytest.mark.sqlite_only(
    "the built-in backups are of SQLite; PostgreSQL has pg_dump"
)


@pytest.fixture(autouse=True)
def no_key_in_the_environment(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv(ENV, "")


@pytest.fixture
def manager(
    app: FastAPI, admin_client: TestClient, db: Session, seed: Seed
) -> Iterator[TestClient]:
    """An administrator with the right to the cloud's settings, not the super-administrator."""
    user = add_user(db, seed.club, "manager", ADMIN_PASSWORD, Role.ADMIN)
    right = {"user_id": user.id, "right": "admin.options", "level": "write"}
    assert admin_client.put(RIGHTS, json=right).status_code < 300
    with TestClient(app) as c:
        web_login(c, "manager", ADMIN_PASSWORD)
        yield c


def _shown(client: TestClient) -> str:
    text: str = client.post(f"{API}/show").json()["recovery_key"]
    return text


def _save(client: TestClient) -> str:
    text = _shown(client)
    r = client.post(f"{API}/confirm", json={"answer": text[-4:]})
    assert r.status_code == 200 and r.json()["saved"] is True
    return text


def _linked(db: Session, seed: Seed, *, backups: str = "off") -> CloudAccount:
    account = CloudAccount(club_id=seed.club.id, provider="google_drive", status="connected")
    db.add_all([account, CloudSettings(club_id=seed.club.id, areas={}, backups_mode=backups)])
    db.commit()
    return account


def _copy(db: Session, seed: Seed, key: str, area: str, *, encrypted: bool = True) -> CloudObject:
    copy = CloudObject(
        club_id=seed.club.id,
        storage_key=key,
        area=area,
        status="uploaded",
        encrypted=encrypted,
        remote_id=f"id-of-{key[-20:]}",
    )
    db.add(copy)
    db.commit()
    return copy


# ---- the page and the API ------------------------------------------------------------------


def test_the_page_step_by_step(admin_client: TestClient) -> None:
    key = BackupKey(service.files_key(storage_settings()))
    text = keys.recovery_text(key)
    card = admin_client.get("/admin/cloud").text
    assert 'data-cloud-key="unsaved"' in card and f'href="{PAGE}"' in card
    page = admin_client.get(PAGE)
    assert page.headers["cache-control"] == "no-store"
    assert key.number in page.text and text not in page.text

    token = page_csrf(admin_client, PAGE)
    shown = admin_client.post(f"{PAGE}/show", data={"csrf_token": token})
    assert shown.status_code == 200 and f'data-recovery-key="{text}"' in shown.text
    assert shown.headers["cache-control"] == "no-store"
    assert text not in admin_client.get(PAGE).text

    form = {"csrf_token": token, "cloud_key_secret": "zzz"}
    wrong = admin_client.post(f"{PAGE}/confirm", data=form)
    assert wrong.status_code == 422 and 'aria-invalid="true"' in wrong.text
    assert text not in wrong.text and "zzz" not in wrong.text
    assert admin_client.get(API).json()["saved"] is False
    form["cloud_key_secret"] = text[-4:].lower()
    done = admin_client.post(f"{PAGE}/confirm", data=form, follow_redirects=False)
    assert done.status_code == 303 and done.headers["location"] == PAGE
    page = admin_client.get(PAGE)
    assert 'data-cloud-key="saved"' in page.text and "data-cloud-key-confirm" not in page.text
    assert 'data-cloud-key="saved"' in admin_client.get("/admin/cloud").text


def test_whole_key_in_either_form_is_a_proof(admin_client: TestClient) -> None:
    key = service.files_key(storage_settings())
    for answer in (keys.recovery_text(BackupKey(key)), crypto.export_key(key)):
        r = admin_client.post(f"{API}/confirm", json={"answer": answer})
        assert r.status_code == 200, r.text
    other = keys.recovery_text(BackupKey(bytes(32)))
    for answer in ("", " ", other, crypto.export_key(bytes(32))):
        assert admin_client.post(f"{API}/confirm", json={"answer": answer}).status_code == 422


def test_a_changed_key_asks_again(
    admin_client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    first = keys.parse_recovery(_save(admin_client)).number
    other = BackupKey(bytes(range(32)))
    monkeypatch.setenv(ENV, keys.recovery_text(other))
    body = admin_client.get(API).json()
    assert (body["saved"], body["key_number"]) == (False, other.number)
    assert body["saved_key_number"] == first
    page = admin_client.get(PAGE).text
    assert 'data-cloud-key="changed"' in page and first in page and other.number in page
    assert _shown(admin_client) == keys.recovery_text(other)
    monkeypatch.setenv(ENV, "")
    assert admin_client.get(API).json()["saved"] is True  # the first one is still on record


def test_a_wrong_setting_is_said_and_breaks_nothing(
    admin_client: TestClient, db: Session, seed: Seed, monkeypatch: pytest.MonkeyPatch
) -> None:
    _linked(db, seed, backups="all")
    monkeypatch.setenv(ENV, "not-a-key")
    assert 'data-cloud-key="invalid"' in admin_client.get("/admin/cloud").text
    assert 'data-cloud-key="invalid"' in admin_client.get(PAGE).text
    assert admin_client.get(API).json()["key_number"] is None
    for action, body in (("show", None), ("confirm", {"answer": "x"})):
        r = admin_client.post(f"{API}/{action}", json=body)
        assert r.status_code == 422 and "not-a-key" not in r.text
    assert _of(admin_client, SOURCE) == []


def test_only_the_superadmin(coach_client: TestClient, manager: TestClient, db: Session) -> None:
    for client in (coach_client, manager):
        for method, url in (
            ("get", PAGE),
            ("post", f"{PAGE}/show"),
            ("post", f"{PAGE}/confirm"),
            ("get", API),
            ("post", f"{API}/show"),
            ("post", f"{API}/confirm"),
        ):
            kw = {"json": {"answer": "x"}} if url == f"{API}/confirm" else {}
            r = client.request(method, url, follow_redirects=False, **kw)
            assert r.status_code == 403, url
    page = manager.get("/admin/cloud")
    assert page.status_code == 200 and "data-cloud-key" not in page.text
    assert PAGE not in page.text
    assert db.scalars(select(AuditLog).where(AuditLog.action.like("cloud_key%"))).all() == []


def test_a_session_left_open_is_asked_again(admin_client: TestClient, db: Session) -> None:
    text = _shown(admin_client)
    token = page_csrf(admin_client, PAGE)
    db.execute(update(UserSession).values(confirmed_at=utcnow() - timedelta(minutes=11)))
    db.commit()
    for action, body in (("show", None), ("confirm", {"answer": text[-4:]})):
        r = admin_client.post(f"{API}/{action}", json=body)
        assert r.status_code == 403 and r.json()["detail"] == "confirmation_required"
        form = {"csrf_token": token, "cloud_key_secret": text[-4:]}
        r = admin_client.post(f"{PAGE}/{action}", data=form, follow_redirects=False)
        assert r.status_code == 403 and "data-confirm-again-page" in r.text
        assert text not in r.text and f'value="{text[-4:]}"' not in r.text
        assert "Остання група ключа хмарних копій" in r.text
    assert admin_client.get(API).json()["saved"] is False


def test_the_key_is_written_nowhere(
    admin_client: TestClient, db: Session, caplog: pytest.LogCaptureFixture
) -> None:
    with caplog.at_level(logging.DEBUG):
        text = _save(admin_client)
        admin_client.get("/admin/audit?action=g:copies")
    secret = keys.parse_recovery(text).secret
    entries = db.scalars(select(AuditLog)).all()
    said = " ".join(f"{e.action} {e.summary} {e.changes} {e.entity_id}" for e in entries)
    first = mirror.primary_club(db)
    assert first is not None
    for form in (text, text.replace("-", ""), secret.hex(), crypto.export_key(secret)):
        assert form not in said and form not in caplog.text and form not in str(first.settings)
    assert "cloud_key_shown" in said and "cloud_key_saved" in said
    log_page = admin_client.get("/admin/audit?action=g:copies").text
    assert "Показано ключ хмарних копій" in log_page and text not in log_page


# ---- «Потребує уваги» ----------------------------------------------------------------------


@sqlite_backups
def test_a_row_while_backups_go_to_the_cloud_and_the_key_is_only_here(
    admin_client: TestClient,
    manager: TestClient,
    db: Session,
    seed: Seed,
    settings: Settings,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    assert _of(admin_client, SOURCE) == []
    account = _linked(db, seed, backups="latest")
    [item] = _of(admin_client, SOURCE)
    assert item["href"] == PAGE and "резервних копій" in item["detail"]
    assert "data-settings-waiting" in admin_client.get("/admin").text
    assert _of(manager, SOURCE) == []
    assert "data-settings-waiting" not in manager.get("/admin").text
    account.status = "reauth"  # the queue waits, the copies are there
    db.commit()
    assert len(_of(admin_client, SOURCE)) == 1
    account.status = "connected"
    db.commit()

    # The backups' own recovery key, once it was confirmed, opens what goes to the cloud.
    key = keys.start(settings)
    assert len(_of(admin_client, SOURCE)) == 1
    keys.confirm(settings, keys.recovery_text(key))
    assert _of(admin_client, SOURCE) == []
    _copy(db, seed, "backups/scm-backup-20260101-030000.zip", "backups")  # an older one
    assert _of(admin_client, SOURCE) == []
    page = admin_client.get(PAGE).text
    assert "data-cloud-key-sealed" in page and "data-cloud-key-copies" in page
    keys.turn_off(settings)
    assert len(_of(admin_client, SOURCE)) == 1

    _save(admin_client)
    assert _of(admin_client, SOURCE) == []
    monkeypatch.setenv(ENV, keys.recovery_text(BackupKey(bytes(range(32)))))
    assert len(_of(admin_client, SOURCE)) == 1  # another key


def test_a_row_for_the_copies_that_are_there(
    admin_client: TestClient, db: Session, seed: Seed, settings: Settings
) -> None:
    account = _linked(db, seed)
    _copy(db, seed, f"{seed.club.id}/athletes/a.jpg", "athletes", encrypted=False)
    _copy(db, seed, "backups/scm-backup-20260101-030000.scmenc", "backups")
    assert _of(admin_client, SOURCE) == []  # neither needs this key
    scan = _copy(db, seed, f"{seed.club.id}/medical/m.jpg", "medical")
    [item] = _of(admin_client, SOURCE)
    assert "зашифрованих копій" in item["detail"]
    assert admin_client.get(API).json()["copies"] == 1
    # Encrypted backups help only when they go to the cloud too.
    key = keys.start(settings)
    keys.confirm(settings, keys.recovery_text(key))
    assert len(_of(admin_client, SOURCE)) == 1
    scan.status = "deleted"
    db.commit()
    assert _of(admin_client, SOURCE) == []
    scan.status = "uploaded"
    db.delete(account)  # the cloud was disconnected on purpose
    db.commit()
    assert _of(admin_client, SOURCE) == []


# ---- a new computer ------------------------------------------------------------------------


@sqlite_backups
def test_a_new_computer_opens_the_old_copies_with_the_saved_key(
    admin_client: TestClient,
    db: Session,
    fake: FakeGoogle,  # noqa: F811
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    account = _connect(admin_client, db, fake)
    _settings(admin_client, medical={"mode": "auto", "encrypt": True})
    admin_client.put("/api/v1/cloud/settings", json={"backups_mode": "all", "backups_keep": 3})
    cert = _cert(admin_client, athlete(admin_client, "Скан", club(admin_client, "Зал")))
    scan = _key_of(db, cert)
    old = storage_settings()
    made = create_backup(old)
    sync.run_sync(db)
    assert {o.status for o in _objects(db)} == {"uploaded"}
    saved = _save(admin_client)
    content = {"backup": made.path.read_bytes(), "scan": current_storage().get(scan)}
    copy = tmp_path / f"{made.name}.enc"
    copy.write_bytes(next(f for f in fake.files.values() if f["name"] == copy.name)["data"])

    # Another ``.secret_key``; Google was connected again, so the sign-in is of this computer.
    new = old.model_copy(update={"secret_key": "the-secret-of-another-computer-0123456789"})
    tokens = service.read_tokens(account, old)
    assert tokens is not None and service.read_tokens(account, new) is None
    service.store_tokens(account, tokens, new)
    db.commit()
    made.path.unlink()
    current_storage().delete(scan)
    monkeypatch.setattr(cli, "Settings", lambda: new)
    with pytest.raises(crypto.WrongKey):
        sync.fetch_backup(db, new)
    assert sync.restore_missing(db, new)["failed"] == 1
    with pytest.raises(SystemExit, match="Wrong encryption key"):
        cli.main(["decrypt", str(copy)])

    monkeypatch.setenv(ENV, saved)
    assert sync.fetch_backup(db, new) == made.name
    assert made.path.read_bytes() == content["backup"]
    assert sync.restore_missing(db, new)["restored"] == 1
    assert current_storage().get(scan) == content["scan"]
    cli.main(["decrypt", str(copy)])
    assert (tmp_path / made.name).read_bytes() == content["backup"]
    # Nor does the new computer ask to save the key that is on paper already.
    assert admin_client.get(API).json()["saved"] is True
