"""«Повторити» on the cloud page repeats what failed: a failed deletion is a deletion again,
never an upload of a file the club has deleted. The table is in ``cloud/service.py``."""

from __future__ import annotations

from collections.abc import Callable
from datetime import timedelta
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import update
from sqlalchemy.orm import Session

from app.core.db import get_db, utcnow
from app.core.storage import LocalStorage, current_storage, storage_settings
from app.modules.cloud import sync
from app.modules.cloud.models import CloudObject
from app.modules.cloud.provider import AuthError, PermanentError, TransientError
from tests.api.conftest_b import athlete, club
from tests.api.test_attention import _of
from tests.api.test_cloud import _cert, _connect, _key_of, _objects, _settings, fake  # noqa: F401
from tests.api.test_cloud_fake_google import FakeGoogle
from tests.conftest import Seed, page_csrf

FORBIDDEN = "forbidden_forbidden"


class Calls:
    """What the provider is asked to do, and the errors it answers with (in turn)."""

    def __init__(self, monkeypatch: pytest.MonkeyPatch) -> None:
        self.names: list[str] = []
        self.fail: list[Exception] = []
        self.checks = 0  # how often it is asked whether a copy is there
        self.no_answer: Exception | None = None
        self.refused = ""  # the copy Drive says nothing about
        self.meanwhile: Callable[[str], None] = lambda remote_id: None
        original = sync.make_provider

        def make(env: Any, account: Any = None) -> Any:
            provider = original(env, account)
            for name in ("upload", "delete", "download", "exists"):
                setattr(provider, name, self._wrap(name, getattr(provider, name)))
            return provider

        monkeypatch.setattr(sync, "make_provider", make)

    def _wrap(self, name: str, real: Any) -> Any:
        def call(*args: Any, **kwargs: Any) -> Any:
            if name == "exists":
                self.checks += 1
                self.meanwhile(args[0])
                if args[0] == self.refused:
                    raise PermanentError("http_403")
                if self.no_answer is not None:
                    raise self.no_answer
                return real(*args, **kwargs)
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
        _retry(admin_client, 0)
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
    _retry(admin_client, 0)  # nothing goes to the cloud or out of it: the copy is kept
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


@pytest.mark.parametrize("remote_id", ["gone", None])
def test_a_deleted_file_without_a_copy_is_finished(
    admin_client: TestClient, db: Session, calls: Calls, remote_id: str | None
) -> None:
    key = _uploaded(admin_client, db, calls)
    (storage_settings().uploads_dir / key).unlink()
    code = "remote_missing" if remote_id else "local_missing"
    _failed_row(db, last_error=code, local_deleted=True, remote_id=remote_id)
    assert "немає ні на диску, ні в хмарі" in _press(admin_client)
    sync.run_sync(db)
    obj = _objects(db)[0]
    assert calls.names == [] and (obj.status, obj.last_error) == ("deleted", None)
    assert _of(admin_client, "cloud.failure") == []


def test_a_file_lost_in_both_places_is_not_hidden(
    admin_client: TestClient, db: Session, calls: Calls
) -> None:
    """Nobody deleted it: the club has to know that the scan is lost."""
    key = _uploaded(admin_client, db, calls)
    (storage_settings().uploads_dir / key).unlink()
    _failed_row(db, last_error="remote_missing")
    assert "Повторювати нічого" in _press(admin_client)
    sync.run_sync(db)
    obj = _objects(db)[0]
    assert calls.names == [] and (obj.status, obj.last_error) == ("error", "remote_missing")


# ---- the ends of a deletion ----------------------------------------------------------------


def _press(client: TestClient) -> str:
    """«Повторити всі» on the page; returns the page with its message."""
    csrf = page_csrf(client, "/admin/cloud")
    return str(client.post("/admin/cloud/retry", data={"csrf_token": csrf}).text)


def test_a_kept_copy_removed_by_hand_is_no_error(
    admin_client: TestClient,
    db: Session,
    fake: FakeGoogle,  # noqa: F811
    calls: Calls,
) -> None:
    key = _uploaded(admin_client, db, calls)
    admin_client.put("/api/v1/cloud/settings", json={"mirror_deletions": False})
    current_storage().delete(key)
    sync.run_sync(db)
    fake.files[str(_objects(db)[0].remote_id)]["trashed"] = True
    sync.run_verify(db)
    obj = _objects(db)[0]
    assert (obj.status, obj.last_error) == ("deleted", None)


def test_a_file_deleted_after_an_interrupted_upload_is_no_error(
    admin_client: TestClient, db: Session, calls: Calls
) -> None:
    key = _key_of(db, _cert(admin_client, athlete(admin_client, "Збій", club(admin_client, "Д"))))
    sync.ingest_spool(db, storage_settings())
    _objects(db)[0].status = "uploading"  # the process was killed here
    db.commit()
    current_storage().delete(key)
    sync.run_sync(db)
    obj = _objects(db)[0]
    assert (obj.status, obj.last_error) == ("deleted", None) and calls.names == []


def test_a_waiting_deletion_stops_when_the_club_keeps_the_copies(
    admin_client: TestClient, db: Session, calls: Calls
) -> None:
    key = _uploaded(admin_client, db, calls)
    calls.fail.append(TransientError("http_503"))
    current_storage().delete(key)
    sync.run_sync(db)
    obj = _objects(db)[0]
    assert obj.status == "delete_pending"
    obj.next_attempt_at = None
    db.commit()
    admin_client.put("/api/v1/cloud/settings", json={"mirror_deletions": False})
    sync.run_sync(db)
    obj = _objects(db)[0]
    assert calls.names == ["delete"] and (obj.status, obj.last_error) == ("uploaded", None)
    assert obj.local_deleted


def test_the_message_says_what_happens(admin_client: TestClient, db: Session, calls: Calls) -> None:
    assert "Помилок немає" in _press(admin_client)
    key = _uploaded(admin_client, db, calls)
    (storage_settings().uploads_dir / key).unlink()
    _failed_row(db, local_deleted=True)
    assert "видалення копії — знову видалення" in _press(admin_client)
    admin_client.put("/api/v1/cloud/settings", json={"mirror_deletions": False})
    _failed_row(db, local_deleted=True)
    page = _press(admin_client)
    assert "залишено в хмарі" in page and "знову видалення" not in page


def test_a_row_changed_meanwhile_is_left_alone(
    admin_client: TestClient, db: Session, calls: Calls, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The job finishes the row between the reading and the writing of the button."""
    _uploaded(admin_client, db, calls)
    obj = _failed_row(db)
    exists = LocalStorage.exists

    def meanwhile(self: LocalStorage, key: str) -> bool:
        obj.status = "deleted"
        db.commit()
        return exists(self, key)

    monkeypatch.setattr(LocalStorage, "exists", meanwhile)
    _retry(admin_client, 0)
    assert _objects(db)[0].status == "deleted"


# ---- backups -------------------------------------------------------------------------------


def _backup_copies(
    db: Session,
    seed: Seed,
    fake: FakeGoogle,  # noqa: F811
    *rows: tuple[str, str | None, bool],
    days: tuple[str, ...] = (),
) -> None:
    """Backups of 1, 2, ... December, not on the disk: (status, error, still in Drive)."""
    for day, (status, code, there) in enumerate(rows, 1):
        name = f"scm-backup-{days[day - 1] if days else f'2026120{day}'}-030000.scmenc"
        fake.files[f"copy-{day}"] = {
            "name": name,
            "parent": "x",
            "data": f"backup {day}".encode(),
            "trashed": not there,
        }
        db.add(
            CloudObject(
                club_id=seed.club.id,
                storage_key=f"backups/{name}",
                area="backups",
                remote_id=f"copy-{day}",
                status=status,
                last_error=code,
            )
        )
    db.commit()


def _keep(client: TestClient, mode: str, keep: int = 7) -> None:
    r = client.put("/api/v1/cloud/settings", json={"backups_mode": mode, "backups_keep": keep})
    assert r.status_code == 200, r.text


def _statuses(db: Session) -> list[str]:
    return [o.status for o in sorted(_objects(db), key=lambda o: o.storage_key)]


def test_a_failed_deletion_of_an_old_backup_is_decided_by_the_retention(
    admin_client: TestClient,
    db: Session,
    seed: Seed,
    fake: FakeGoogle,  # noqa: F811
    calls: Calls,
) -> None:
    _backup_copies(db, seed, fake, ("uploaded", None, True), ("uploaded", None, True))
    _keep(admin_client, "latest")
    calls.fail.append(PermanentError("http_400"))
    sync.run_sync(db)
    assert _statuses(db) == ["error", "uploaded"]
    _retry(admin_client)
    sync.run_sync(db)
    assert calls.names == ["delete", "delete"] and _statuses(db) == ["deleted", "uploaded"]


@pytest.mark.parametrize("mode", ["all", "off"])
def test_a_waiting_deletion_of_a_backup_follows_the_settings(
    admin_client: TestClient,
    db: Session,
    seed: Seed,
    fake: FakeGoogle,  # noqa: F811
    calls: Calls,
    mode: str,
) -> None:
    _backup_copies(db, seed, fake, ("delete_pending", None, True), ("uploaded", None, True))
    _keep(admin_client, mode)
    sync.run_sync(db)
    assert calls.names == [] and _statuses(db) == ["uploaded", "uploaded"]


def test_a_backup_that_is_not_there_never_costs_the_real_one(
    admin_client: TestClient,
    db: Session,
    seed: Seed,
    fake: FakeGoogle,  # noqa: F811
    calls: Calls,
) -> None:
    _backup_copies(db, seed, fake, ("error", "http_400", True), ("error", "remote_missing", False))
    _keep(admin_client, "latest")
    for _ in range(3):
        admin_client.post("/api/v1/cloud/retry")
        sync.run_sync(db)
    assert calls.names == [] and _statuses(db) == ["uploaded", "deleted"]
    assert not fake.files["copy-1"]["trashed"]


def test_fewer_copies_wanted_do_not_cost_the_real_one(
    admin_client: TestClient,
    db: Session,
    seed: Seed,
    fake: FakeGoogle,  # noqa: F811
    calls: Calls,
) -> None:
    _backup_copies(db, seed, fake, ("uploaded", None, True), ("error", "remote_missing", False))
    _keep(admin_client, "all", 2)
    for _ in range(2):
        admin_client.post("/api/v1/cloud/retry")
        sync.run_sync(db)
    _keep(admin_client, "latest")
    sync.run_sync(db)
    assert calls.names == [] and _statuses(db)[0] == "uploaded"


@pytest.mark.parametrize("there", [True, False])
def test_an_unclear_row_of_the_old_version_is_looked_up(
    admin_client: TestClient,
    db: Session,
    seed: Seed,
    fake: FakeGoogle,  # noqa: F811
    calls: Calls,
    there: bool,
) -> None:
    """1.5.0 left ``local_missing`` both for a copy that is there and for one that is not."""
    _backup_copies(db, seed, fake, ("uploaded", None, True), ("error", "local_missing", there))
    _keep(admin_client, "all", 2)
    admin_client.post("/api/v1/cloud/retry")
    sync.run_sync(db)
    assert _statuses(db) == ["uploaded", "uploaded" if there else "error"]
    _keep(admin_client, "latest")
    sync.run_sync(db)
    sync.run_sync(db)
    assert calls.names == (["delete"] if there else [])
    assert fake.files["copy-1"].get("trashed", False) is there


def test_nothing_is_deleted_before_the_kept_copy_is_confirmed(
    admin_client: TestClient,
    db: Session,
    seed: Seed,
    fake: FakeGoogle,  # noqa: F811
    calls: Calls,
) -> None:
    _backup_copies(db, seed, fake, ("uploaded", None, True), ("uploaded", None, True))
    _keep(admin_client, "latest")
    for error in (TransientError("timeout"), PermanentError("http_400")):
        calls.no_answer = error
        sync.run_sync(db)
        assert calls.names == [] and _statuses(db) == ["uploaded", "uploaded"]
    calls.no_answer = None
    fake.files["copy-2"]["trashed"] = True  # by hand, and the daily check has not been yet
    sync.run_sync(db)
    sync.run_sync(db)
    assert calls.names == [] and _statuses(db) == ["uploaded", "error"]
    assert not fake.files["copy-1"]["trashed"]


def test_the_confirmation_asks_a_limited_number_of_times(
    admin_client: TestClient,
    db: Session,
    seed: Seed,
    fake: FakeGoogle,  # noqa: F811
    calls: Calls,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(sync, "CONFIRM_CALLS", 3, raising=False)
    monkeypatch.setattr(sync, "CONFIRM_NEWEST", 1, raising=False)
    _backup_copies(db, seed, fake, *[("uploaded", None, True)] * 6)
    _keep(admin_client, "all", 5)
    sync.run_sync(db)
    assert calls.checks == 3 and calls.names == []  # not all are confirmed yet
    sync.run_sync(db)
    assert calls.checks <= 6 and calls.names == ["delete"]
    assert _statuses(db) == ["deleted", *["uploaded"] * 5]


def test_a_backup_gone_from_both_places_has_an_ending(
    admin_client: TestClient,
    db: Session,
    seed: Seed,
    fake: FakeGoogle,  # noqa: F811
    calls: Calls,
) -> None:
    _backup_copies(db, seed, fake, ("uploaded", None, False))
    _keep(admin_client, "all")
    sync.run_verify(db)
    assert _statuses(db) == ["error"]  # the club is told
    assert len(_of(admin_client, "cloud.failure")) == 1
    _press(admin_client)
    assert _statuses(db) == ["deleted"] and _of(admin_client, "cloud.failure") == []


def test_the_newest_backup_that_is_there_is_fetched(
    admin_client: TestClient,
    db: Session,
    seed: Seed,
    fake: FakeGoogle,  # noqa: F811
    calls: Calls,
) -> None:
    _backup_copies(db, seed, fake, ("uploaded", None, True), ("uploaded", None, False))
    name = "scm-backup-20261201-030000.scmenc"
    assert sync.fetch_backup(db, storage_settings()) == name
    assert (storage_settings().backups_dir / name).read_bytes() == b"backup 1"


def _told(client: TestClient) -> bool:
    """The page and «Потребує уваги» say that old backups are not deleted (both or none)."""
    page = "data-cloud-retention" in client.get("/admin/cloud").text
    items = [i for i in _of(client, "cloud.failure") if i["key"] == "retention"]
    assert page is bool(items)
    return page


def test_a_retention_that_stands_still_is_told(
    admin_client: TestClient,
    db: Session,
    seed: Seed,
    fake: FakeGoogle,  # noqa: F811
    calls: Calls,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _backup_copies(db, seed, fake, ("uploaded", None, True), ("uploaded", None, True))
    _keep(admin_client, "latest")
    calls.no_answer = PermanentError("http_403")
    for _ in range(2):
        sync.run_sync(db)
        assert calls.names == [] and _told(admin_client)
    calls.no_answer = None
    sync.run_sync(db)
    assert calls.names == ["delete"] and not _told(admin_client)


def test_a_retention_that_waits_for_a_day_is_told(
    admin_client: TestClient,
    db: Session,
    seed: Seed,
    fake: FakeGoogle,  # noqa: F811
    calls: Calls,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _backup_copies(db, seed, fake, ("uploaded", None, True), ("uploaded", None, True))
    _keep(admin_client, "latest")
    calls.no_answer = TransientError("timeout")
    now = utcnow()
    with monkeypatch.context() as clock:
        clock.setattr(sync, "utcnow", lambda: now - timedelta(hours=20))
        sync.run_sync(db)
    assert not _told(admin_client)
    for obj in _objects(db):
        obj.last_error = None
    db.commit()
    with monkeypatch.context() as clock:
        clock.setattr(sync, "utcnow", lambda: now - timedelta(hours=26))
        sync.run_sync(db)
    sync.run_sync(db)  # the later tries do not begin the day again
    assert calls.names == [] and _told(admin_client)
    _keep(admin_client, "off")  # nothing is to be deleted any more
    sync.run_sync(db)
    assert not _told(admin_client)


def test_one_refused_copy_does_not_stop_the_daily_check(
    admin_client: TestClient,
    db: Session,
    seed: Seed,
    fake: FakeGoogle,  # noqa: F811
    calls: Calls,
) -> None:
    _backup_copies(db, seed, fake, ("uploaded", None, True), ("uploaded", None, False))
    calls.refused = "copy-1"
    sync.run_verify(db)
    assert _statuses(db) == ["uploaded", "error"]


def test_the_daily_check_leaves_a_row_the_sync_has_finished(
    admin_client: TestClient,
    db: Session,
    seed: Seed,
    fake: FakeGoogle,  # noqa: F811
    calls: Calls,
) -> None:
    _backup_copies(db, seed, fake, ("uploaded", None, False), ("uploaded", None, False))

    def finished(remote_id: str) -> None:
        """While Drive is asked about the first copy, the sync deletes both."""
        with get_db().session() as other:
            other.execute(update(CloudObject).values(status="deleted"))
            other.commit()

    calls.meanwhile = finished
    sync.run_verify(db)
    assert calls.checks == 1 and _statuses(db) == ["deleted", "deleted"]


def test_a_backup_dated_in_the_future_takes_no_place(
    admin_client: TestClient,
    db: Session,
    seed: Seed,
    fake: FakeGoogle,  # noqa: F811
    calls: Calls,
) -> None:
    up = ("uploaded", None, True)
    _backup_copies(db, seed, fake, up, up, up, days=("20261201", "20261202", "20300101"))
    _keep(admin_client, "latest")
    sync.run_sync(db)
    # Which of the last two is newer is not known: both stay.
    assert calls.names == ["delete"] and _statuses(db) == ["deleted", "uploaded", "uploaded"]
    # A backup made after the wrong date was noticed: now the other two are the older ones.
    later = utcnow() + timedelta(seconds=2)
    fake.files["new"] = {"name": "n", "parent": "x", "data": b"new"}
    db.add(
        CloudObject(
            club_id=seed.club.id,
            storage_key=f"backups/scm-backup-{later:%Y%m%d-%H%M%S}.scmenc",
            area="backups",
            remote_id="new",
            status="uploaded",
        )
    )
    db.commit()
    sync.run_sync(db)
    by_id = {o.remote_id: o.status for o in _objects(db)}
    assert by_id == {
        "copy-1": "deleted",
        "copy-2": "deleted",
        "copy-3": "deleted",
        "new": "uploaded",
    }
    assert not fake.files["new"].get("trashed")


def test_the_only_backup_is_kept_whatever_its_date(
    admin_client: TestClient,
    db: Session,
    seed: Seed,
    fake: FakeGoogle,  # noqa: F811
    calls: Calls,
) -> None:
    up = ("uploaded", None, True)
    _backup_copies(db, seed, fake, up, days=("20300101",))
    _keep(admin_client, "latest")
    sync.run_sync(db)
    assert calls.names == [] and _statuses(db) == ["uploaded"]


# ---- a file that is not on the disk --------------------------------------------------------


@pytest.mark.parametrize("mirror", [True, False])
def test_a_lost_file_ends_when_its_record_lets_it_go(
    admin_client: TestClient, db: Session, calls: Calls, mirror: bool
) -> None:
    key = _uploaded(admin_client, db, calls)
    admin_client.put("/api/v1/cloud/settings", json={"mirror_deletions": mirror})
    (storage_settings().uploads_dir / key).unlink()
    _failed_row(db, last_error="remote_missing")
    current_storage().delete(key)  # the scan was replaced, or its record deleted for good
    sync.run_sync(db)
    assert _objects(db)[0].status == "deleted" and _of(admin_client, "cloud.failure") == []


def test_a_restore_asked_before_the_deletion_is_dropped(
    admin_client: TestClient, db: Session, calls: Calls
) -> None:
    key = _uploaded(admin_client, db, calls)
    (storage_settings().uploads_dir / key).unlink()
    url = f"/api/v1/cloud/objects/{_objects(db)[0].id}/restore"
    assert admin_client.post(url).status_code == 202
    current_storage().delete(key)
    sync.run_sync(db)
    assert calls.names == ["delete"] and not current_storage().exists(key)


def test_a_restored_file_is_not_a_deleted_one(
    admin_client: TestClient, db: Session, calls: Calls
) -> None:
    key = _uploaded(admin_client, db, calls)
    admin_client.put("/api/v1/cloud/settings", json={"mirror_deletions": False})
    current_storage().delete(key)
    sync.run_sync(db)
    assert _objects(db)[0].local_deleted
    url = f"/api/v1/cloud/objects/{_objects(db)[0].id}/restore"
    assert admin_client.post(url).status_code == 202
    sync.run_sync(db)
    obj = _objects(db)[0]
    assert current_storage().exists(key) and not obj.local_deleted
