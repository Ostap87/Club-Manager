"""«Повторити» on the cloud page repeats what failed: a failed deletion is a deletion again,
never an upload of a file the club has deleted. The table is in ``cloud/service.py``."""

from __future__ import annotations

from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

from app.core.storage import current_storage, storage_settings
from app.modules.cloud import sync
from app.modules.cloud.models import CloudObject
from app.modules.cloud.provider import AuthError, PermanentError, TransientError
from tests.api.conftest_b import athlete, club
from tests.api.test_attention import _of
from tests.api.test_cloud import _cert, _connect, _key_of, _objects, _settings, fake  # noqa: F401
from tests.api.test_cloud_fake_google import FakeGoogle
from tests.conftest import Seed

FORBIDDEN = "forbidden_forbidden"


class Calls:
    """What the provider is asked to do, and the errors it answers with (in turn)."""

    def __init__(self, monkeypatch: pytest.MonkeyPatch) -> None:
        self.names: list[str] = []
        self.fail: list[Exception] = []
        original = sync.make_provider

        def make(env: Any, account: Any = None) -> Any:
            provider = original(env, account)
            for name in ("upload", "delete", "download"):
                setattr(provider, name, self._wrap(name, getattr(provider, name)))
            return provider

        monkeypatch.setattr(sync, "make_provider", make)

    def _wrap(self, name: str, real: Any) -> Any:
        def call(*args: Any, **kwargs: Any) -> Any:
            self.names.append(name)
            if self.fail:
                raise self.fail.pop(0)
            return real(*args, **kwargs)

        return call


@pytest.fixture
def calls(
    admin_client: TestClient,
    db: Session,
    fake: FakeGoogle,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> Calls:
    _connect(admin_client, db, fake)
    _settings(admin_client, medical={"mode": "auto", "encrypt": True})
    admin_client.put("/api/v1/cloud/settings", json={"mirror_deletions": True})
    return Calls(monkeypatch)


def _uploaded(client: TestClient, db: Session, calls: Calls) -> str:
    """A scan with its copy in the cloud; returns its storage key."""
    key = _key_of(db, _cert(client, athlete(client, "Повтор", club(client, "Дім"))))
    sync.run_sync(db)
    assert _objects(db)[0].status == "uploaded" and calls.names == ["upload"]
    calls.names.clear()
    return key


def _retry(client: TestClient, queued: int = 1) -> None:
    assert client.post("/api/v1/cloud/retry").json() == {"queued": queued}


def _failed_row(db: Session, **values: Any) -> CloudObject:
    """The row as an older version left it: an error, with nothing said about its kind."""
    obj = _objects(db)[0]
    row = {"status": "error", "last_error": "http_400", "attempts": 1, **values}
    for name, value in row.items():
        setattr(obj, name, value)
    db.commit()
    return obj


def test_a_failed_deletion_is_deleted_again_and_never_uploaded(
    admin_client: TestClient,
    db: Session,
    fake: FakeGoogle,  # noqa: F811
    calls: Calls,
) -> None:
    key = _uploaded(admin_client, db, calls)
    calls.fail.append(PermanentError("http_400"))
    current_storage().delete(key)
    sync.run_sync(db)
    obj = _objects(db)[0]
    assert (obj.status, obj.last_error) == ("error", "http_400")
    _retry(admin_client)
    sync.run_sync(db)
    obj = _objects(db)[0]
    assert calls.names == ["delete", "delete"]
    assert obj.status == "deleted" and fake.files[obj.remote_id]["trashed"] is True
    _retry(admin_client, 0)


def test_a_failed_deletion_is_called_so(
    admin_client: TestClient, db: Session, calls: Calls
) -> None:
    key = _uploaded(admin_client, db, calls)
    calls.fail.append(PermanentError("http_400"))
    current_storage().delete(key)
    sync.run_sync(db)
    page = admin_client.get("/admin/cloud").text
    assert "Не вдалося видалити копію" in page and "видалення: 1" in page
    titles = [i["title"] for i in _of(admin_client, "cloud.failure")]
    assert titles == ["Частину копій не видалено з хмари"]
    # Another file that was not uploaded: both are named.
    _cert(admin_client, athlete(admin_client, "Другий", club(admin_client, "Дім2")))
    calls.fail.append(PermanentError("http_400"))
    sync.run_sync(db)
    page = admin_client.get("/admin/cloud").text
    assert page.count("Не вдалося видалити копію") == 1 and "видалення: 1" in page
    titles = [i["title"] for i in _of(admin_client, "cloud.failure")]
    assert titles == ["Частину файлів не скопійовано або не видалено з хмари"]


def test_a_deletion_that_ran_out_of_attempts_is_repeated_by_the_area_button(
    admin_client: TestClient, db: Session, calls: Calls, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("SCM_CLOUD_MAX_ATTEMPTS", "1")
    key = _uploaded(admin_client, db, calls)
    calls.fail.append(TransientError("http_503"))
    current_storage().delete(key)
    sync.run_sync(db)
    assert _objects(db)[0].status == "error"
    assert admin_client.post("/api/v1/cloud/retry?area=insurance").json() == {"queued": 0}
    assert admin_client.post("/api/v1/cloud/retry?area=medical").json() == {"queued": 1}
    sync.run_sync(db)
    assert calls.names == ["delete", "delete"] and _objects(db)[0].status == "deleted"


def test_a_failed_upload_is_uploaded_again(
    admin_client: TestClient, db: Session, calls: Calls
) -> None:
    _cert(admin_client, athlete(admin_client, "Повтор", club(admin_client, "Дім")))
    calls.fail.append(PermanentError("http_400"))
    sync.run_sync(db)
    obj = _objects(db)[0]
    assert obj.status == "error"
    page = admin_client.get("/admin/cloud").text
    assert "Не вдалося видалити копію" not in page and "видалення:" not in page
    _retry(admin_client)
    sync.run_sync(db)
    assert calls.names == ["upload", "upload"] and _objects(db)[0].status == "uploaded"


def test_a_failed_restore_is_restored_again(
    admin_client: TestClient, db: Session, calls: Calls
) -> None:
    key = _uploaded(admin_client, db, calls)
    (storage_settings().uploads_dir / key).unlink()  # the disk lost it: nobody deleted it
    url = f"/api/v1/cloud/objects/{_objects(db)[0].id}/restore"
    assert admin_client.post(url).status_code == 202
    calls.fail.append(PermanentError(FORBIDDEN))
    sync.run_sync(db)
    obj = _objects(db)[0]
    assert (obj.status, obj.last_error) == ("uploaded", FORBIDDEN)  # the copy is still there
    _retry(admin_client, 0)
    assert admin_client.post(url).status_code == 202
    sync.run_sync(db)
    assert calls.names == ["download", "download"] and current_storage().exists(key)


def test_lost_access_in_the_middle_keeps_the_deletion(
    admin_client: TestClient, db: Session, calls: Calls
) -> None:
    key = _uploaded(admin_client, db, calls)
    calls.fail.append(AuthError("invalid_grant"))
    current_storage().delete(key)
    sync.run_sync(db)
    assert _objects(db)[0].status == "delete_pending"


# ---- the file is there again ---------------------------------------------------------------


@pytest.mark.parametrize("failed", [True, False])
def test_a_file_that_came_back_keeps_its_copy(
    admin_client: TestClient, db: Session, calls: Calls, failed: bool
) -> None:
    """In a manual area a new file queues nothing: the deletion ordered before must not go on."""
    key = _uploaded(admin_client, db, calls)
    data = current_storage().get(key)
    assert data is not None
    calls.fail.append(PermanentError("http_400") if failed else TransientError("http_503"))
    current_storage().delete(key)
    sync.run_sync(db)
    _settings(admin_client, medical={"mode": "manual", "encrypt": True})
    current_storage().put(key, data)
    if failed:
        _retry(admin_client)
    else:
        _objects(db)[0].next_attempt_at = None
        db.commit()
    sync.run_sync(db)
    obj = _objects(db)[0]
    assert calls.names == ["delete"]
    assert obj.status == "uploaded" and not obj.local_deleted
    # Deleted once more: now the copy goes too.
    current_storage().delete(key)
    sync.run_sync(db)
    assert calls.names == ["delete", "delete"] and _objects(db)[0].status == "deleted"


def test_a_file_back_after_a_failed_deletion_and_deleted_again_loses_its_copy(
    admin_client: TestClient, db: Session, calls: Calls
) -> None:
    key = _uploaded(admin_client, db, calls)
    data = current_storage().get(key)
    assert data is not None
    calls.fail.append(PermanentError("http_400"))
    current_storage().delete(key)
    sync.run_sync(db)
    current_storage().put(key, data)
    current_storage().delete(key)
    sync.run_sync(db)
    assert calls.names == ["delete", "delete"] and _objects(db)[0].status == "deleted"


# ---- rows of an older version --------------------------------------------------------------


@pytest.mark.parametrize("code", ["http_400", "local_missing"])
def test_an_old_failed_deletion_is_recognised(
    admin_client: TestClient, db: Session, calls: Calls, code: str
) -> None:
    """``local_missing``: the old «Повторити» had already turned the deletion into an upload."""
    key = _uploaded(admin_client, db, calls)
    (storage_settings().uploads_dir / key).unlink()
    _failed_row(db, last_error=code, local_deleted=True)
    _retry(admin_client)
    sync.run_sync(db)
    assert calls.names == ["delete"] and _objects(db)[0].status == "deleted"


@pytest.mark.parametrize("deleted", [True, False])
def test_the_only_copy_is_kept_when_nobody_asks_to_delete_it(
    admin_client: TestClient, db: Session, calls: Calls, deleted: bool
) -> None:
    key = _uploaded(admin_client, db, calls)
    if deleted:  # deleted on purpose, but the club now keeps the copies
        admin_client.put("/api/v1/cloud/settings", json={"mirror_deletions": False})
    (storage_settings().uploads_dir / key).unlink()
    _failed_row(db, local_deleted=deleted)
    _retry(admin_client)
    sync.run_sync(db)
    obj = _objects(db)[0]
    assert calls.names == [] and (obj.status, obj.last_error) == ("uploaded", None)
    # A file lost by the disk can be brought back from the page.
    assert ("data-cloud-missing" in admin_client.get("/admin/cloud").text) is not deleted


def test_an_old_error_of_a_file_that_is_here_is_uploaded(
    admin_client: TestClient, db: Session, calls: Calls
) -> None:
    _uploaded(admin_client, db, calls)
    _failed_row(db)
    _retry(admin_client)
    sync.run_sync(db)
    assert calls.names == ["upload"] and _objects(db)[0].status == "uploaded"


def test_nothing_is_repeated_when_both_copies_are_gone(
    admin_client: TestClient, db: Session, calls: Calls
) -> None:
    key = _uploaded(admin_client, db, calls)
    (storage_settings().uploads_dir / key).unlink()
    _failed_row(db, last_error="remote_missing", local_deleted=True)
    _retry(admin_client, 0)
    sync.run_sync(db)
    obj = _objects(db)[0]
    assert calls.names == [] and (obj.status, obj.last_error) == ("error", "remote_missing")


def test_a_failed_deletion_of_an_old_backup_is_decided_by_the_retention(
    admin_client: TestClient, db: Session, seed: Seed, calls: Calls
) -> None:
    for day in (1, 2):
        db.add(
            CloudObject(
                club_id=seed.club.id,
                storage_key=f"backups/scm-backup-2026120{day}-030000.zip",
                area="backups",
                remote_id=f"copy-{day}",
                status="uploaded",
            )
        )
    db.commit()
    url = "/api/v1/cloud/settings"
    admin_client.put(url, json={"backups_mode": "latest", "backups_keep": 7})
    calls.fail.append(PermanentError("http_400"))
    sync.run_sync(db)
    old = next(o for o in _objects(db) if o.remote_id == "copy-1")
    assert old.status == "error"
    _retry(admin_client)
    sync.run_sync(db)
    assert calls.names == ["delete", "delete"]
    old = next(o for o in _objects(db) if o.remote_id == "copy-1")
    assert old.status == "deleted"
    # The club keeps more copies by the time of the retry: this one is wanted again.
    old.status, old.last_error = "error", "http_400"
    db.commit()
    admin_client.put(url, json={"backups_mode": "all", "backups_keep": 7})
    _retry(admin_client)
    sync.run_sync(db)
    assert calls.names == ["delete", "delete"]
    assert {o.status for o in _objects(db)} == {"uploaded"}
