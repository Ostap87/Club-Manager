"""Cloud module: connect (device flow), settings, queueing (listener / button / bulk),
the sync job with retries and errors, verify, restore, backups, RBAC / IDOR, audit
without tokens, module toggle. Google is an in-memory fake (no network)."""

from __future__ import annotations

import io
import json
from collections.abc import Callable, Iterator
from datetime import timedelta
from typing import Any

import pytest
from fastapi.testclient import TestClient
from PIL import Image
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.backup import create_backup
from app.core.config import DEFAULT_MODULES
from app.core.jobs import collect_jobs
from app.core.models import AuditLog, Role
from app.core.modules.registry import ModuleRegistry
from app.core.storage import current_storage, storage_settings
from app.modules.cloud import crypto, service, sync
from app.modules.cloud.models import CloudAccount, CloudObject
from app.modules.cloud.provider import PermanentError
from tests.api.conftest_b import athlete, club, disable_module, set_level
from tests.api.test_cloud_fake_google import ACCESS, REFRESH, FakeGoogle
from tests.conftest import ADMIN_PASSWORD, Seed, add_user, web_login

URL_CERT = "/api/v1/medical/certificates"


def _png() -> bytes:
    out = io.BytesIO()
    Image.new("RGB", (30, 40), (10, 120, 30)).save(out, "PNG")
    return out.getvalue()


@pytest.fixture
def fake(monkeypatch: pytest.MonkeyPatch) -> Iterator[FakeGoogle]:
    g = FakeGoogle()
    monkeypatch.setenv("SCM_CLOUD_GOOGLE_CLIENT_ID", "client-id.apps.googleusercontent.com")
    monkeypatch.setenv("SCM_CLOUD_GOOGLE_CLIENT_SECRET", "client-secret")
    monkeypatch.setenv("SCM_CLOUD_ENCRYPTION_KEY", "")
    monkeypatch.setattr(service, "http_transport", g.transport())
    launched: list[Callable[[], None]] = []
    monkeypatch.setattr(service, "connect_launcher", launched.append)
    yield g


def _connect(client: TestClient, db: Session, fake: FakeGoogle) -> CloudAccount:
    r = client.post("/api/v1/cloud/connect")
    assert r.status_code == 202, r.text
    acc = db.scalar(select(CloudAccount))
    assert acc is not None
    env = service.cloud_env()
    assert sync._connect_step(db, acc, storage_settings(), env) is False  # device code
    db.refresh(acc)
    assert acc.user_code == "ABC-DEF-GHIJ"
    assert sync._connect_step(db, acc, storage_settings(), env) is False  # still pending
    fake.approved = True
    assert sync._connect_step(db, acc, storage_settings(), env) is True
    db.refresh(acc)
    assert acc.status == "connected" and acc.account_email == "club@example.org"
    return acc


def _settings(client: TestClient, **areas: dict[str, Any]) -> None:
    r = client.put("/api/v1/cloud/settings", json={"areas": areas})
    assert r.status_code == 200, r.text


def _cert(client: TestClient, athlete_id: str) -> str:
    data = {"athlete_id": athlete_id, "issued_on": "2026-01-10", "valid_until": "2027-01-10"}
    r = client.post(URL_CERT, data=data, files={"file": ("s.png", _png(), "image/png")})
    assert r.status_code == 201, r.text
    return str(r.json()["id"])


def _key_of(db: Session, cert_id: str) -> str:
    from app.modules.medical.models import MedicalCertificate

    c = db.get(MedicalCertificate, cert_id)
    assert c is not None and c.file_key
    db.expire_all()
    return c.file_key


def _objects(db: Session) -> list[CloudObject]:
    db.expire_all()
    return list(db.scalars(select(CloudObject).order_by(CloudObject.created_at)))


# ---- pages and access ------------------------------------------------------------------


def test_not_connected_state_and_app_works_without_cloud(admin_client: TestClient) -> None:
    r = admin_client.get("/admin/cloud")
    assert r.status_code == 200
    assert 'data-cloud-account="not_connected"' in r.text
    assert "SCM_CLOUD_GOOGLE_CLIENT_ID" in r.text  # not configured on this server
    s = admin_client.get("/api/v1/cloud/status").json()
    assert s["status"] == "not_connected" and s["configured"] is False
    assert admin_client.post("/api/v1/cloud/connect").status_code == 422


def test_coach_cannot_connect_or_change_settings(
    coach_client: TestClient, admin_client: TestClient, seed: Seed, fake: FakeGoogle
) -> None:
    assert coach_client.get("/admin/cloud").status_code == 403
    assert coach_client.post("/api/v1/cloud/connect").status_code == 403
    assert coach_client.put("/api/v1/cloud/settings", json={}).status_code == 403
    assert coach_client.get("/api/v1/cloud/settings").status_code == 403
    assert coach_client.post("/api/v1/cloud/retry").status_code == 403
    assert coach_client.get("/api/v1/cloud/status").status_code == 403  # level none
    assert set_level(admin_client, seed, "cloud", "read") == 204
    body = coach_client.get("/api/v1/cloud/status").json()
    assert body["areas"] == [] and body["account_email"] is None


def test_connect_device_flow_tokens_encrypted_and_not_exposed(
    admin_client: TestClient, db: Session, fake: FakeGoogle
) -> None:
    acc = _connect(admin_client, db, fake)
    assert acc.token_blob and ACCESS not in acc.token_blob and REFRESH not in acc.token_blob
    page = admin_client.get("/admin/cloud").text
    status = admin_client.get("/api/v1/cloud/status").text
    for text in (page, status):
        for secret in (ACCESS, REFRESH, "DEVICE-CODE-SECRET", "client-secret"):
            assert secret not in text
    assert "club@example.org" in page
    audit = " ".join(
        json.dumps([a.action, a.summary, a.changes], ensure_ascii=False)
        for a in db.scalars(select(AuditLog).where(AuditLog.action.like("cloud_%")))
    )
    assert "cloud_connected" in audit and ACCESS not in audit and REFRESH not in audit
    # disconnect: tokens gone locally, revoked in the background
    r = admin_client.post("/api/v1/cloud/disconnect")
    assert r.status_code == 204
    assert db.scalar(select(CloudAccount)) is None


def test_denied_device_flow_shows_error(
    admin_client: TestClient, db: Session, fake: FakeGoogle
) -> None:
    fake.denied = True
    admin_client.post("/api/v1/cloud/connect")
    acc = db.scalar(select(CloudAccount))
    assert acc is not None
    sync._connect_step(db, acc, storage_settings(), service.cloud_env())
    assert sync._connect_step(db, acc, storage_settings(), service.cloud_env()) is True
    db.refresh(acc)
    assert acc.status == "error" and acc.last_error == "access_denied"
    assert "Доступ не надано" in admin_client.get("/admin/cloud").text


# ---- settings ---------------------------------------------------------------------------


def test_sensitive_areas_encrypted_by_default_and_plain_needs_confirmation(
    admin_client: TestClient, db: Session
) -> None:
    s = admin_client.get("/api/v1/cloud/settings").json()
    assert s["areas"]["medical"] == {"mode": "off", "encrypt": True, "sensitive": True}
    assert s["areas"]["athletes"]["encrypt"] is False
    r = admin_client.put(
        "/api/v1/cloud/settings", json={"areas": {"medical": {"mode": "auto", "encrypt": False}}}
    )
    assert r.status_code == 422 and r.json()["errors"] == {
        "encrypt_medical": "cloud.error.confirm_plain"
    }
    r = admin_client.put(
        "/api/v1/cloud/settings",
        json={"areas": {"medical": {"mode": "auto", "encrypt": False, "confirm_plain": True}}},
    )
    assert r.status_code == 200 and r.json()["areas"]["medical"]["encrypt"] is False
    row = db.scalar(select(AuditLog).where(AuditLog.action == "cloud_settings_changed"))
    assert row is not None and row.changes == {
        "areas": [
            {"medical": {"mode": "off", "encrypt": True}},
            {"medical": {"mode": "auto", "encrypt": False}},
        ]
    }


def test_backup_settings_are_superadmin_only(app: Any, db: Session, seed: Seed) -> None:
    add_user(db, seed.club, "admin2", ADMIN_PASSWORD, Role.ADMIN)
    with TestClient(app) as c:
        web_login(c, "admin2", ADMIN_PASSWORD)
        assert c.put("/api/v1/cloud/settings", json={"backups_mode": "all"}).status_code == 403
        assert "data-cloud-backups" not in c.get("/admin/cloud").text


# ---- queueing and the sync job ------------------------------------------------------------


def test_listener_queues_automatic_areas_only_and_job_uploads_encrypted(
    admin_client: TestClient, db: Session, fake: FakeGoogle
) -> None:
    _connect(admin_client, db, fake)
    _settings(
        admin_client,
        medical={"mode": "auto", "encrypt": True},
        athletes={"mode": "manual", "encrypt": False},
    )
    home = club(admin_client, "Дім")
    a = athlete(admin_client, "Хмара", home)
    cert = _cert(admin_client, a)
    key = _key_of(db, cert)
    # a photo (manual area) is not queued automatically
    admin_client.put(f"/api/v1/athletes/{a}/photo", files={"photo": ("p.png", _png(), "image/png")})
    stats = sync.run_sync(db)
    objs = _objects(db)
    assert [o.storage_key for o in objs] == [key]
    o = objs[0]
    assert o.status == "uploaded" and o.encrypted and o.remote_id and stats.uploaded == 1
    stored = fake.files[o.remote_id]
    local = current_storage().get(key)
    assert local is not None and local not in stored["data"]
    assert crypto.decrypt_bytes(stored["data"], service.files_key()) == local
    assert stored["name"] == key.rsplit("/", 1)[-1] + ".enc" and "Хмара" not in stored["name"]
    folders = {f["name"] for f in fake.files.values() if f.get("folder")}
    assert {"Sport Club Manager", "Test Club", "medical"} <= folders
    badge = admin_client.get(f"/medical/{cert}").text
    assert 'data-cloud-badge="uploaded"' in badge
    assert (
        admin_client.get("/api/v1/cloud/objects", params={"key": key}).json()["status"]
        == "uploaded"
    )


def test_manual_button_queues_and_coach_rules(
    admin_client: TestClient, coach_client: TestClient, db: Session, seed: Seed, fake: FakeGoogle
) -> None:
    _connect(admin_client, db, fake)
    _settings(admin_client, medical={"mode": "manual", "encrypt": True})
    mine = club(admin_client, "Мій", [seed.coach.id])
    other = club(admin_client, "Чужий")
    key_mine = _key_of(db, _cert(admin_client, athlete(admin_client, "Свій", mine)))
    key_other = _key_of(db, _cert(admin_client, athlete(admin_client, "Чужий", other)))
    assert _objects(db) == []
    set_level(admin_client, seed, "medical", "read")
    # coach without the cloud permission
    assert coach_client.post("/api/v1/cloud/uploads", json={"key": key_mine}).status_code == 403
    set_level(admin_client, seed, "cloud", "read")
    assert coach_client.post("/api/v1/cloud/uploads", json={"key": key_mine}).status_code == 403
    set_level(admin_client, seed, "cloud", "write")
    # IDOR: a file of an athlete the coach cannot see is "not found", even by key
    assert coach_client.post("/api/v1/cloud/uploads", json={"key": key_other}).status_code == 404
    assert coach_client.get("/api/v1/cloud/objects", params={"key": key_other}).status_code == 404
    r = coach_client.post("/api/v1/cloud/uploads", json={"key": key_mine})
    assert r.status_code == 202 and r.json()["status"] == "queued"
    # admin queues another club's... key of another club id is never readable
    assert (
        admin_client.post(
            "/api/v1/cloud/uploads", json={"key": "01XXXXXXXXXXXXXXXXXXXXXXXX/medical/x.png"}
        ).status_code
        == 404
    )
    audit = db.scalars(select(AuditLog).where(AuditLog.action == "cloud_upload_requested")).all()
    assert (
        len(audit) == 1
        and audit[0].summary == "medical"
        and key_mine not in json.dumps(audit[0].changes)
    )
    # area switched off: the button is refused
    _settings(admin_client, medical={"mode": "off", "encrypt": True})
    r = admin_client.post("/api/v1/cloud/uploads", json={"key": key_other})
    assert r.status_code == 422


def test_bulk_upload_and_web_button(
    admin_client: TestClient, db: Session, fake: FakeGoogle
) -> None:
    _connect(admin_client, db, fake)
    home = club(admin_client, "Дім")
    keys = [
        _key_of(db, _cert(admin_client, athlete(admin_client, f"Б{i}", home))) for i in range(3)
    ]
    _settings(admin_client, medical={"mode": "manual", "encrypt": True})
    assert admin_client.post("/api/v1/cloud/areas/medical/upload-all").json() == {"queued": 3}
    assert admin_client.post("/api/v1/cloud/areas/medical/upload-all").json() == {"queued": 0}
    assert sorted(o.storage_key for o in _objects(db)) == sorted(keys)
    sync.run_sync(db)
    assert {o.status for o in _objects(db)} == {"uploaded"}
    assert admin_client.post("/api/v1/cloud/areas/nope/upload-all").status_code == 404


def test_retries_with_backoff_then_error(
    admin_client: TestClient, db: Session, fake: FakeGoogle, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("SCM_CLOUD_MAX_ATTEMPTS", "2")
    account = _connect(admin_client, db, fake)
    sync.run_sync(db)
    db.refresh(account)
    assert account.last_sync_at is None
    page = admin_client.get("/").text
    assert "data-cloud-sync" in page and "club@example.org" not in page
    _settings(admin_client, medical={"mode": "auto", "encrypt": True})
    _cert(admin_client, athlete(admin_client, "Ретрай", club(admin_client, "Дім")))
    sync.run_sync(db)  # the first file uploads (and creates the folders)
    o = _objects(db)[0]
    assert o.status == "uploaded"
    last_sync = account.last_sync_at
    assert last_sync is not None
    # a second file fails with 500 twice
    _cert(admin_client, athlete(admin_client, "Ретрай2", club(admin_client, "Дім2")))
    fake.fail_next.append((503, {}, {}))
    sync.run_sync(db)
    o2 = _objects(db)[1]
    assert o2.status == "queued" and o2.attempts == 1 and o2.last_error == "http_503"
    assert o2.next_attempt_at is not None
    assert account.last_sync_at == last_sync
    sync.run_sync(db)  # not due yet: nothing happens
    assert _objects(db)[1].attempts == 1
    assert account.last_sync_at == last_sync
    o2.next_attempt_at = o2.next_attempt_at - timedelta(hours=1)
    db.commit()
    fake.fail_next.append((429, {}, {"Retry-After": "5"}))
    sync.run_sync(db)
    o2 = _objects(db)[1]
    assert o2.status == "error" and o2.attempts == 2
    # admin retries the errors
    assert admin_client.post("/api/v1/cloud/retry").json() == {"queued": 1}
    sync.run_sync(db)
    assert _objects(db)[1].status == "uploaded"


def test_quota_warning_clears_after_recovery(
    admin_client: TestClient, db: Session, fake: FakeGoogle
) -> None:
    _connect(admin_client, db, fake)
    _settings(admin_client, medical={"mode": "auto", "encrypt": True})
    _cert(admin_client, athlete(admin_client, "Quota", club(admin_client, "Club")))
    fake.fail_next.append((403, {"error": {"errors": [{"reason": "storageQuotaExceeded"}]}}, {}))
    sync.run_sync(db)
    account = db.scalar(select(CloudAccount))
    assert account and account.last_error == "quota"
    admin_client.post("/api/v1/cloud/retry")
    sync.run_sync(db)
    db.refresh(account)
    assert account.last_error is None and account.last_sync_at


def test_quota_full_and_revoked_token(
    admin_client: TestClient, db: Session, fake: FakeGoogle
) -> None:
    _connect(admin_client, db, fake)
    _settings(admin_client, medical={"mode": "auto", "encrypt": True})
    _cert(admin_client, athlete(admin_client, "Квота", club(admin_client, "Дім")))
    fake.fail_next.append((403, {"error": {"errors": [{"reason": "storageQuotaExceeded"}]}}, {}))
    sync.run_sync(db)
    o = _objects(db)[0]
    assert o.status == "error" and o.last_error == "quota"
    # Google revoked the refresh token while the access token expired
    acc = db.scalar(select(CloudAccount))
    assert acc is not None
    tokens = service.read_tokens(acc)
    assert tokens is not None
    service.store_tokens(acc, type(tokens)(tokens.access_token, tokens.refresh_token, 0))
    db.commit()
    fake.revoked = True
    admin_client.post("/api/v1/cloud/retry")
    sync.run_sync(db)
    db.refresh(acc)
    assert acc.status == "reauth" and acc.last_error == "invalid_grant"
    assert _objects(db)[0].status == "queued"  # waits for the reconnect, no attempt used
    assert "Підключити знову" in admin_client.get("/admin/cloud").text


def test_verify_requeues_missing_remote_copies(
    admin_client: TestClient, db: Session, fake: FakeGoogle
) -> None:
    _connect(admin_client, db, fake)
    _settings(admin_client, medical={"mode": "auto", "encrypt": True})
    _cert(admin_client, athlete(admin_client, "Перевірка", club(admin_client, "Дім")))
    sync.run_sync(db)
    o = _objects(db)[0]
    fake.files[o.remote_id]["trashed"] = True  # someone deleted it in Drive
    assert sync.run_verify(db) == 1
    o = _objects(db)[0]
    assert o.status == "queued" and o.remote_id is None
    sync.run_sync(db)
    assert _objects(db)[0].status == "uploaded"


def test_restore_from_cloud_checks_sha256(
    admin_client: TestClient, db: Session, fake: FakeGoogle
) -> None:
    _connect(admin_client, db, fake)
    _settings(admin_client, medical={"mode": "auto", "encrypt": True})
    cert = _cert(admin_client, athlete(admin_client, "Відновлення", club(admin_client, "Дім")))
    key = _key_of(db, cert)
    sync.run_sync(db)
    original = current_storage().get(key)
    path = storage_settings().uploads_dir / key
    path.unlink()  # disk loss (not a purge: no storage event)
    page = admin_client.get("/admin/cloud").text
    assert "data-cloud-missing" in page
    o = _objects(db)[0]
    r = admin_client.post(f"/api/v1/cloud/objects/{o.id}/restore")
    assert r.status_code == 202
    sync.run_sync(db)
    assert current_storage().get(key) == original
    assert db.scalar(select(AuditLog).where(AuditLog.action == "cloud_restored")) is not None
    # a damaged copy is not written back
    path.unlink()
    o = _objects(db)[0]
    good = fake.files[o.remote_id]["data"]
    fake.files[o.remote_id]["data"] = crypto.encrypt_bytes(b"tampered", service.files_key())
    admin_client.post(f"/api/v1/cloud/objects/{o.id}/restore")
    sync.run_sync(db)
    assert not path.exists() and _objects(db)[0].last_error == "checksum_mismatch"
    fake.files[o.remote_id]["data"] = good
    counts = sync.restore_missing(db, storage_settings())
    assert counts["restored"] == 1 and current_storage().get(key) == original


def test_mirror_deletions_off_by_default(
    admin_client: TestClient, db: Session, fake: FakeGoogle
) -> None:
    _connect(admin_client, db, fake)
    _settings(admin_client, medical={"mode": "auto", "encrypt": True})
    key = _key_of(
        db, _cert(admin_client, athlete(admin_client, "Видалення", club(admin_client, "Дім")))
    )
    sync.run_sync(db)
    current_storage().delete(key)  # purge
    sync.run_sync(db)
    o = _objects(db)[0]
    assert o.status == "uploaded" and o.local_deleted and not fake.files[o.remote_id].get("trashed")
    admin_client.put("/api/v1/cloud/settings", json={"mirror_deletions": True})
    key2 = _key_of(
        db, _cert(admin_client, athlete(admin_client, "Видалення2", club(admin_client, "Дім2")))
    )
    sync.run_sync(db)
    current_storage().delete(key2)
    sync.run_sync(db)
    o2 = _objects(db)[1]
    assert o2.status == "deleted" and fake.files[o2.remote_id]["trashed"] is True


@pytest.mark.sqlite_only("the built-in backups are of SQLite; PostgreSQL has pg_dump")
def test_backups_uploaded_encrypted_with_retention(
    admin_client: TestClient, db: Session, fake: FakeGoogle
) -> None:
    _connect(admin_client, db, fake)
    r = admin_client.put(
        "/api/v1/cloud/settings", json={"backups_mode": "latest", "backups_keep": 3}
    )
    assert r.status_code == 200
    first = create_backup(storage_settings())
    sync.run_sync(db)
    objs = _objects(db)
    assert [o.storage_key for o in objs] == [f"backups/{first.name}"]
    assert objs[0].status == "uploaded" and objs[0].encrypted
    remote = fake.files[objs[0].remote_id]
    assert remote["data"][:5] == b"SCMC1" and remote["name"].endswith(".zip.enc")
    parents = {f["name"] for f in fake.files.values() if f.get("folder")}
    assert "backups" in parents
    import time

    time.sleep(1.1)  # backup names have a one-second resolution
    second = create_backup(storage_settings())
    sync.run_sync(db)
    sync.run_sync(db)
    by_key = {o.storage_key: o for o in _objects(db)}
    assert by_key[f"backups/{second.name}"].status == "uploaded"
    assert by_key[f"backups/{first.name}"].status == "deleted"
    # fetch-backup downloads and decrypts the latest one
    (storage_settings().backups_dir / second.name).unlink()
    assert sync.fetch_backup(db, storage_settings()) == second.name
    assert (storage_settings().backups_dir / second.name).is_file()


@pytest.mark.sqlite_only("the built-in backups are of SQLite; PostgreSQL has pg_dump")
def test_encrypted_backup_goes_to_the_cloud_as_it_is(
    admin_client: TestClient, db: Session, fake: FakeGoogle
) -> None:
    """One recovery key opens it wherever the copy comes from; a copy made before the
    encryption was turned on comes back by its own way."""
    from app.core.backup import keys, verify_backup

    _connect(admin_client, db, fake)
    admin_client.put("/api/v1/cloud/settings", json={"backups_mode": "all", "backups_keep": 3})
    settings = storage_settings()
    plain = create_backup(settings)
    key = keys.start(settings)
    keys.confirm(settings, keys.recovery_text(key))
    own = create_backup(settings)
    sync.run_sync(db)
    names = {f["name"]: f for f in fake.files.values()}
    assert names[own.name]["data"] == own.path.read_bytes()
    assert names[plain.name + ".enc"]["data"][:5] == b"SCMC1"
    content = {b.name: b.path.read_bytes() for b in (plain, own)}
    for with_records in (True, False):
        if not with_records:  # disk loss: only the listing of the cloud is left
            for o in _objects(db):
                db.delete(o)
            db.commit()
        for b in (plain, own):
            b.path.unlink()
            assert sync.fetch_backup(db, settings, b.name) == b.name
            assert b.path.read_bytes() == content[b.name]
        own.path.unlink()
        assert sync.fetch_backup(db, settings) == own.name  # the newest one
    verify_backup(own.path, [key])


@pytest.mark.sqlite_only("the built-in backups are of SQLite; PostgreSQL has pg_dump")
def test_an_encrypted_backup_without_records_is_checked(
    admin_client: TestClient, db: Session, fake: FakeGoogle, capsys: pytest.CaptureFixture[str]
) -> None:
    from app.core.backup import keys

    _connect(admin_client, db, fake)
    admin_client.put("/api/v1/cloud/settings", json={"backups_mode": "all", "backups_keep": 3})
    settings = storage_settings()
    key = keys.start(settings)
    keys.confirm(settings, keys.recovery_text(key))
    own = create_backup(settings)
    sync.run_sync(db)
    for o in _objects(db):
        db.delete(o)
    db.commit()
    remote = next(f for f in fake.files.values() if f["name"] == own.name)
    whole = remote["data"]
    own.path.unlink()

    remote["data"] = whole[:-40] + bytes(40)
    with pytest.raises(SystemExit, match="damaged"):
        sync.fetch_backup(db, settings)
    assert not own.path.exists()
    path = own.path.with_name("part")
    path.write_bytes(whole)
    with pytest.raises(SystemExit, match="incomplete"):
        sync._check_sealed(settings, path, len(whole) + 1)
    path.unlink()

    remote["data"] = whole
    capsys.readouterr()
    assert sync.fetch_backup(db, settings) == own.name
    assert "backup check" not in capsys.readouterr().err
    (settings.data_dir / keys.KEYS_NAME).unlink()  # another computer
    own.path.unlink()
    assert sync.fetch_backup(db, settings) == own.name
    err = capsys.readouterr().err
    assert f"backup check {own.name}" in err and key.number in err


def test_names_from_the_cloud_are_checked() -> None:
    name = "scm-backup-20260101-030000"
    assert sync._backup_name(f"{name}.zip.enc") == f"{name}.zip"
    assert sync._backup_name(f"{name}.scmenc") == f"{name}.scmenc"
    for bad in (f"{name}.zip", f"{name}.scmenc.enc", f"../{name}.scmenc", "notes.zip.enc"):
        assert sync._backup_name(bad) is None


def test_transient_and_permanent_errors_from_a_custom_provider(
    admin_client: TestClient, db: Session, fake: FakeGoogle, monkeypatch: pytest.MonkeyPatch
) -> None:
    _connect(admin_client, db, fake)
    _settings(admin_client, medical={"mode": "auto", "encrypt": True})
    _cert(admin_client, athlete(admin_client, "Пров", club(admin_client, "Дім")))
    original = sync.make_provider

    def failing(env: Any, account: Any = None) -> Any:
        p = original(env, account)

        def boom(*_a: Any, **_k: Any) -> str:
            raise PermanentError("http_400")

        p.upload = boom  # type: ignore[method-assign]
        return p

    monkeypatch.setattr(sync, "make_provider", failing)
    sync.run_sync(db)
    o = _objects(db)[0]
    assert o.status == "error" and o.last_error == "http_400" and o.attempts == 1


def test_interrupted_and_crashing_uploads_do_not_get_stuck(
    admin_client: TestClient, db: Session, fake: FakeGoogle, monkeypatch: pytest.MonkeyPatch
) -> None:
    _connect(admin_client, db, fake)
    _settings(admin_client, medical={"mode": "auto", "encrypt": True})
    home = club(admin_client, "Дім")
    _cert(admin_client, athlete(admin_client, "Один", home))
    sync.ingest_spool(db, storage_settings())
    o = _objects(db)[0]
    o.status = "uploading"  # the process was killed in the middle of an upload
    db.commit()
    sync.run_sync(db)
    assert _objects(db)[0].status == "uploaded"

    # An unexpected exception inside one upload marks that row and the run goes on.
    _cert(admin_client, athlete(admin_client, "Два", home))
    original = sync.make_provider

    def failing(env: Any, account: Any = None) -> Any:
        p = original(env, account)

        def boom(*_a: Any, **_k: Any) -> str:
            raise KeyError("id")

        p.upload = boom  # type: ignore[method-assign]
        return p

    monkeypatch.setattr(sync, "make_provider", failing)
    sync.run_sync(db)
    second = _objects(db)[1]
    assert (second.status, second.last_error) == ("error", "internal")
    monkeypatch.setattr(sync, "make_provider", original)
    assert admin_client.post("/api/v1/cloud/retry").status_code in (200, 202, 204)
    sync.run_sync(db)
    assert _objects(db)[1].status == "uploaded"


def test_failed_restore_does_not_block_the_queue(
    admin_client: TestClient, db: Session, fake: FakeGoogle
) -> None:
    _connect(admin_client, db, fake)
    _settings(admin_client, medical={"mode": "auto", "encrypt": True})
    home = club(admin_client, "Дім")
    key = _key_of(db, _cert(admin_client, athlete(admin_client, "Один", home)))
    sync.run_sync(db)
    (storage_settings().uploads_dir / key).unlink()
    lost = _objects(db)[0]
    assert admin_client.post(f"/api/v1/cloud/objects/{lost.id}/restore").status_code == 202
    _cert(admin_client, athlete(admin_client, "Два", home))
    # Drive refuses the download with a permanent error (e.g. 403).
    fake.fail_next.append((403, {"error": {"errors": [{"reason": "forbidden"}]}}, {}))
    sync.run_sync(db)
    by_key = {o.storage_key: o for o in _objects(db)}
    first = by_key.pop(key)
    (second,) = by_key.values()
    assert first.restore_requested is False and first.last_error == "forbidden_forbidden"
    assert second.status == "uploaded"  # uploads still ran in the same pass
    acc = db.scalar(select(CloudAccount))
    assert acc is not None
    db.refresh(acc)
    assert acc.status == "connected"


def test_second_connect_does_not_replace_the_pending_code(
    admin_client: TestClient, db: Session, fake: FakeGoogle
) -> None:
    assert admin_client.post("/api/v1/cloud/connect").status_code == 202
    acc = db.scalar(select(CloudAccount))
    assert acc is not None
    sync._connect_step(db, acc, storage_settings(), service.cloud_env())
    r = admin_client.post("/api/v1/cloud/connect")
    assert r.status_code == 422, r.text
    db.refresh(acc)
    assert acc.user_code == "ABC-DEF-GHIJ"


def test_badge_rendering_does_not_write(
    admin_client: TestClient, db: Session, fake: FakeGoogle
) -> None:
    from app.modules.cloud.models import CloudSettings

    a = athlete(admin_client, "Бейдж", club(admin_client, "Дім"))
    _cert(admin_client, a)
    assert admin_client.get(f"/athletes/{a}").status_code == 200
    db.expire_all()
    assert db.scalar(select(CloudSettings)) is None


@pytest.mark.sqlite_only("the built-in backups are of SQLite; PostgreSQL has pg_dump")
def test_fetch_backup_on_a_fresh_installation_lists_the_cloud(
    admin_client: TestClient,
    db: Session,
    fake: FakeGoogle,
    tmp_path: Any,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _connect(admin_client, db, fake)
    admin_client.put("/api/v1/cloud/settings", json={"backups_mode": "all", "backups_keep": 3})
    backup = create_backup(storage_settings())
    sync.run_sync(db)
    # Disk loss: the new database knows nothing about the uploaded copies.
    for o in _objects(db):
        db.delete(o)
    db.commit()
    (storage_settings().backups_dir / backup.name).unlink()
    assert sync.fetch_backup(db, storage_settings()) == backup.name
    restored = storage_settings().backups_dir / backup.name
    assert restored.is_file() and restored.read_bytes()[:2] == b"PK"
    with pytest.raises(SystemExit):
        sync.fetch_backup(db, storage_settings(), "scm-backup-19990101-000000.zip")

    # A copy downloaded by hand can be decrypted with the CLI.
    from app.modules.cloud import __main__ as cli

    monkeypatch.setattr(cli, "Settings", storage_settings)
    enc = tmp_path / (backup.name + ".enc")
    remote = next(f for f in fake.files.values() if f["name"] == enc.name)
    enc.write_bytes(remote["data"])
    cli.main(["decrypt", str(enc)])
    assert (tmp_path / backup.name).read_bytes() == restored.read_bytes()
    with pytest.raises(SystemExit):
        cli.main(["decrypt", str(enc)])  # refuses to overwrite


# ---- module toggle ---------------------------------------------------------------------------


def test_module_disabled_nothing_queued_no_routes(
    admin_client: TestClient, db: Session, fake: FakeGoogle
) -> None:
    _connect(admin_client, db, fake)
    _settings(admin_client, medical={"mode": "auto", "encrypt": True})
    disable_module(admin_client, "cloud")
    cert = _cert(admin_client, athlete(admin_client, "Вимк", club(admin_client, "Дім")))
    sync.run_sync(db)
    assert _objects(db) == []
    assert admin_client.get("/admin/cloud").status_code == 404
    assert admin_client.get("/api/v1/cloud/status").status_code == 404
    assert "data-cloud-badge" not in admin_client.get(f"/medical/{cert}").text


def test_jobs_only_when_installed() -> None:
    reg = ModuleRegistry()
    reg.load([m for m in DEFAULT_MODULES if m != "app.modules.cloud"])
    assert not [j for j in collect_jobs(reg) if j.id.startswith("cloud.")]
    reg.load(DEFAULT_MODULES)
    assert {"cloud.sync", "cloud.verify"} <= {j.id for j in collect_jobs(reg)}


def _folders(fake: FakeGoogle) -> list[str]:
    return sorted(f["name"] for f in fake.files.values() if f.get("folder"))


def test_reconnect_after_revoke_keeps_the_account_queue_and_drive_folders(
    admin_client: TestClient, db: Session, fake: FakeGoogle
) -> None:
    """Real Drive, 2026-12-13: after the user removed the app in the Google account the
    "Підключити знову" button disconnected the account instead of starting a new device
    flow. It must reconnect in place and reuse the existing Drive folders."""
    _connect(admin_client, db, fake)
    _settings(admin_client, medical={"mode": "auto", "encrypt": True})
    home = club(admin_client, "Дім")
    _cert(admin_client, athlete(admin_client, "Перший", home))
    sync.run_sync(db)
    folders = _folders(fake)
    fake.revoked = True  # the access token dies at once, the refresh gets invalid_grant
    _cert(admin_client, athlete(admin_client, "Другий", home))
    sync.run_sync(db)
    acc = db.scalar(select(CloudAccount))
    assert acc is not None and acc.status == "reauth"
    page = admin_client.get("/admin/cloud").text
    assert 'action="/admin/cloud/connect" data-cloud-reconnect' in page
    r = admin_client.post("/admin/cloud/connect", follow_redirects=False)
    assert r.status_code == 303
    db.expire_all()
    acc = db.scalar(select(CloudAccount))
    assert acc is not None and acc.status == "connecting" and acc.folder_ids  # kept
    assert fake.revokes == 0  # nothing was disconnected
    fake.revoked = False
    fake.approved = True
    env = service.cloud_env()
    assert sync._connect_step(db, acc, storage_settings(), env) is False  # device code
    assert sync._connect_step(db, acc, storage_settings(), env) is True
    sync.run_sync(db)
    assert {o.status for o in _objects(db)} == {"uploaded"}  # the queue went out
    assert _folders(fake) == folders  # no second "Sport Club Manager"


def test_restore_missing_with_unreadable_tokens_asks_to_reconnect(
    admin_client: TestClient, db: Session, fake: FakeGoogle
) -> None:
    """Real Drive, 2026-12-13: a backup restored on a new disk with only
    SCM_CLOUD_ENCRYPTION_KEY set has tokens sealed with the old app secret.
    restore-missing said "failed 1" with no reason and the state was not saved."""
    acc = _connect(admin_client, db, fake)
    acc.token_blob = crypto.seal_token("{}", "another-installation-secret")
    db.commit()
    counts = sync.restore_missing(db, storage_settings())
    assert counts["reconnect"] == 1 and counts["failed"] == 0
    db.expire_all()
    acc = db.scalar(select(CloudAccount))
    assert acc is not None and (acc.status, acc.last_error) == ("reauth", "token_unreadable")
    assert "секретним ключем іншої установки" in admin_client.get("/admin/cloud").text


def test_reconnect_with_another_google_account_forgets_the_cached_folders(
    admin_client: TestClient, db: Session, fake: FakeGoogle
) -> None:
    acc = _connect(admin_client, db, fake)
    _settings(admin_client, medical={"mode": "auto", "encrypt": True})
    _cert(admin_client, athlete(admin_client, "Папки", club(admin_client, "Дім")))
    sync.run_sync(db)
    db.refresh(acc)
    assert acc.folder_ids
    acc.account_email, acc.status = "previous@example.org", "reauth"
    db.commit()
    assert admin_client.post("/admin/cloud/connect", follow_redirects=False).status_code == 303
    db.expire_all()
    acc = db.scalar(select(CloudAccount))
    assert acc is not None
    env = service.cloud_env()
    fake.approved = True
    sync._connect_step(db, acc, storage_settings(), env)
    assert sync._connect_step(db, acc, storage_settings(), env) is True
    db.refresh(acc)
    assert acc.account_email == "club@example.org" and acc.folder_ids == {}
