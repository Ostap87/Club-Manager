"""Background side of the cloud module: everything that talks to the cloud.

* ``storage.listener`` / ``backup.created`` hooks only drop a line into the spool folder
  ``data/cloud/spool`` (no database write inside the caller's transaction, no network).
* ``cloud.sync`` (every 3 min): ingest the spool, finish a pending device authorization,
  restore requested files, mirror deletions, upload queued objects with retries and
  backoff, apply backup retention, refresh the quota.
* ``cloud.verify`` (daily): check that uploaded copies still exist (re-queue missing ones)
  and queue local files of "automatic" areas that have no copy yet.
* The connect worker (a thread started by the "Connect" button) runs the device flow.

Network calls never happen inside an open database write: rows are committed before.
Errors are stored as short codes; tokens and file contents are never logged.
"""

from __future__ import annotations

import contextlib
import hashlib
import logging
import os
import sys
import tempfile
import time
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

from sqlalchemy import select, update
from sqlalchemy.orm import Session

from app.core.audit.service import record
from app.core.backup.service import (
    SEALED_SUFFIX,
    BackupError,
    BackupKeyNeeded,
    is_valid_backup_name,
    moment_of,
    verify_backup,
)
from app.core.config import Settings
from app.core.db import get_db, utcnow
from app.core.errors import ValidationFailed
from app.core.ids import new_id
from app.core.jobs import partly_failed
from app.core.modules.registry import ModuleAccess
from app.core.storage import StorageEvent, current_storage, key_area, storage_settings
from app.modules.cloud import crypto
from app.modules.cloud.areas import BACKUPS, BY_KEY
from app.modules.cloud.models import (
    LOCAL_MISSING,
    REMOTE_MISSING,
    UNCONFIRMED,
    AccountStatus,
    AreaMode,
    BackupMode,
    CloudAccount,
    CloudObject,
    CloudSettings,
    ObjectStatus,
)
from app.modules.cloud.provider import (
    AuthError,
    CloudProvider,
    NotFoundError,
    Pending,
    PermanentError,
    ProviderError,
    QuotaExceeded,
    TransientError,
    UploadMeta,
)
from app.modules.cloud.service import (
    MODULE,
    ROOT_FOLDER,
    area_config,
    aware,
    cloud_env,
    club_name,
    files_key,
    get_settings_row,
    launch,
    make_provider,
    read_tokens,
    spool_dir,
    store_tokens,
    unconfirmed_since,
)
from app.modules.cloud.settings import CloudEnv

log = logging.getLogger("scm.cloud")

BACKOFF_MINUTES = (1, 5, 30, 120, 720)
QUOTA_REFRESH = timedelta(hours=1)
SYNC_TIME_BUDGET_SECONDS = 150
# Before a backup is deleted in the cloud, the kept ones are looked for there.
CONFIRM_NEWEST = 10  # asked about every time
CONFIRM_AGE = timedelta(hours=36)  # older ones: seen by ``cloud.verify`` within this time
CONFIRM_CALLS = 50  # per run
CLOCK_SLACK = timedelta(hours=1)  # a date this much ahead is no wrong clock yet
_MIME = {
    "jpg": "image/jpeg",
    "jpeg": "image/jpeg",
    "png": "image/png",
    "webp": "image/webp",
    "pdf": "application/pdf",
    "zip": "application/zip",
}


def backoff(attempts: int) -> timedelta:
    return timedelta(minutes=BACKOFF_MINUTES[min(max(attempts, 1), len(BACKOFF_MINUTES)) - 1])


# ---- spool -------------------------------------------------------------------------------


def _spool(op: str, value: str, settings: Settings | None = None) -> None:
    folder = spool_dir(settings or storage_settings())
    folder.mkdir(parents=True, exist_ok=True)
    tmp = folder / f".{new_id()}.tmp"
    tmp.write_text(f"{op}\n{value}\n", encoding="utf-8")
    os.replace(tmp, folder / f"{new_id()}.{op}")


def on_storage_event(event: StorageEvent) -> None:
    """``storage.listener``: remember the change for the next ``cloud.sync`` run."""
    _spool(event.op, event.key)


def on_backup_created(settings: Settings, info: Any) -> None:
    """``backup.created``: queue the new backup zip for clubs that upload backups."""
    _spool("backup", str(info.name), settings)  # also from the CLI, without a storage


def ingest_spool(session: Session, settings: Settings) -> int:
    folder = spool_dir(settings)
    if not folder.is_dir():
        return 0
    entries = sorted(p for p in folder.iterdir() if p.is_file() and not p.name.startswith("."))
    n = 0
    access: dict[str, bool] = {}
    for path in entries:
        try:
            op, value = [*path.read_text(encoding="utf-8").splitlines(), "", ""][:2]
        except OSError:
            continue
        if op == "backup":
            n += _ingest_backup(session, value)
        elif op in ("put", "delete"):
            n += _ingest_file(session, op, value, access)
        session.commit()
        with contextlib.suppress(OSError):
            path.unlink()
    return n


def _enabled(session: Session, club_id: str, cache: dict[str, bool]) -> bool:
    if club_id not in cache:
        cache[club_id] = ModuleAccess(session, club_id).is_enabled(MODULE)
    return cache[club_id]


def _object(session: Session, club_id: str, key: str) -> CloudObject | None:
    return session.scalar(
        select(CloudObject).where(CloudObject.club_id == club_id, CloudObject.storage_key == key)
    )


def _ingest_file(session: Session, op: str, key: str, access: dict[str, bool]) -> int:
    parts = key.split("/")
    if len(parts) < 3:
        return 0
    club_id, area = parts[0], key_area(key)
    if not _enabled(session, club_id, access):
        return 0
    obj = _object(session, club_id, key)
    row = session.scalar(select(CloudSettings).where(CloudSettings.club_id == club_id))
    if op == "put":
        mode, _enc = area_config(row, area)
        if mode != AreaMode.AUTO or area not in BY_KEY:
            return 0
        acc = session.scalar(select(CloudAccount).where(CloudAccount.club_id == club_id))
        if acc is None or acc.status != AccountStatus.CONNECTED:
            return 0
        if obj is None:
            session.add(
                CloudObject(
                    club_id=club_id, storage_key=key, area=area, status="queued", attempts=0
                )
            )
            return 1
        if obj.status in (ObjectStatus.DELETED, ObjectStatus.ERROR, ObjectStatus.DELETE_PENDING):
            obj.status, obj.attempts, obj.next_attempt_at = ObjectStatus.QUEUED.value, 0, None
            obj.local_deleted = False
            return 1
        return 0
    # delete: the local file was removed on purpose (purge / replaced file)
    if obj is None:
        return 0
    obj.local_deleted = True
    obj.restore_requested = False
    waiting = obj.status in (ObjectStatus.QUEUED, ObjectStatus.ERROR)
    copied = obj.status == ObjectStatus.UPLOADED or (waiting and obj.remote_id is not None)
    if copied and row is not None and row.mirror_deletions:
        obj.status = ObjectStatus.DELETE_PENDING.value
        obj.attempts, obj.next_attempt_at = 0, None
    elif waiting:
        obj.status = ObjectStatus.DELETED.value  # nothing to upload any more
    return 1


def _ingest_backup(session: Session, name: str) -> int:
    n = 0
    for row in session.scalars(
        select(CloudSettings).where(CloudSettings.backups_mode != BackupMode.OFF.value)
    ):
        acc = session.scalar(select(CloudAccount).where(CloudAccount.club_id == row.club_id))
        if acc is None or acc.status != AccountStatus.CONNECTED:
            continue
        if not ModuleAccess(session, row.club_id).is_enabled(MODULE):
            continue
        key = f"backups/{name}"
        if _object(session, row.club_id, key) is None:
            session.add(
                CloudObject(
                    club_id=row.club_id, storage_key=key, area=BACKUPS, status="queued", attempts=0
                )
            )
            n += 1
    return n


# ---- provider per account ----------------------------------------------------------------


@dataclass
class SyncStats:
    uploaded: int = 0
    failed: int = 0
    deleted: int = 0
    restored: int = 0
    queued: int = 0
    errors: list[str] = field(default_factory=list)


def _provider(account: CloudAccount, env: CloudEnv, settings: Settings) -> CloudProvider | None:
    tokens = read_tokens(account, settings)
    if tokens is None:
        account.status = AccountStatus.REAUTH.value
        account.last_error = "token_unreadable"
        return None
    provider = make_provider(env, account)
    provider.connect(tokens)
    return provider


def _save_provider_state(
    account: CloudAccount, provider: CloudProvider, settings: Settings
) -> None:
    if provider.tokens_changed and provider.tokens is not None:
        store_tokens(account, provider.tokens, settings)
        provider.tokens_changed = False
    cache = getattr(provider, "folder_cache", None)
    if getattr(provider, "folders_changed", False) and cache is not None:
        account.folder_ids = dict(cache)
        provider.folders_changed = False  # type: ignore[attr-defined]


def _sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as fh:
        for block in iter(lambda: fh.read(1024 * 1024), b""):
            h.update(block)
    return h.hexdigest()


def _fail(obj: CloudObject, err: ProviderError | str, env: CloudEnv, now: datetime) -> None:
    code = err if isinstance(err, str) else err.code
    obj.last_error = code[:64]
    if isinstance(err, TransientError):
        obj.attempts += 1
        if obj.attempts >= env.max_attempts:
            obj.status = ObjectStatus.ERROR.value
            obj.next_attempt_at = None
        else:
            obj.status = (
                ObjectStatus.DELETE_PENDING.value
                if obj.status == ObjectStatus.DELETE_PENDING
                else ObjectStatus.QUEUED.value
            )
            wait = backoff(obj.attempts)
            if err.retry_after:
                wait = max(wait, timedelta(seconds=err.retry_after))
            obj.next_attempt_at = now + wait
    else:
        obj.attempts += 1
        obj.status = ObjectStatus.ERROR.value
        obj.next_attempt_at = None


def _upload_one(
    session: Session,
    obj: CloudObject,
    provider: CloudProvider,
    settings: Settings,
    env: CloudEnv,
    row: CloudSettings,
    folder_club: str,
) -> None:
    """Upload one object. Commits before and after the network call."""
    now = utcnow()
    obj.status = ObjectStatus.UPLOADING.value
    session.commit()
    _mode, encrypt = area_config(row, obj.area)
    key = files_key(settings, env)
    name = obj.storage_key.rsplit("/", 1)[-1]
    ext = name.rsplit(".", 1)[-1].lower()
    if obj.area == BACKUPS:
        folder: tuple[str, ...] = (ROOT_FOLDER, "backups")
        source = settings.backups_dir / name
        if not source.is_file():
            _fail(obj, LOCAL_MISSING, env, now)
            session.commit()
            return
        sha = _sha256_file(source)
        size = source.stat().st_size
        if name.endswith(SEALED_SUFFIX):
            # Encrypted already, with the owner's recovery key: it goes as it is, so that
            # one key opens it wherever the copy comes from.
            meta = UploadMeta(folder, name, "application/octet-stream")
            remote_id = provider.upload(obj.storage_key, source, meta)
        else:
            with tempfile.TemporaryDirectory(dir=settings.backups_dir, prefix=".cloud-") as tmp:
                enc_path = Path(tmp) / (name + ".enc")
                crypto.encrypt_file(source, enc_path, key)
                meta = UploadMeta(folder, name + ".enc", "application/octet-stream")
                remote_id = provider.upload(obj.storage_key, enc_path, meta)
        encrypted = True
    else:
        data = current_storage().get(obj.storage_key)
        if data is None:
            _fail(obj, LOCAL_MISSING, env, now)
            session.commit()
            return
        sha = _sha256(data)
        folder = (ROOT_FOLDER, folder_club, obj.area)
        if encrypt:
            payload = crypto.encrypt_bytes(data, key)
            meta = UploadMeta(folder, name + ".enc", "application/octet-stream")
        else:
            payload = data
            meta = UploadMeta(folder, name, _MIME.get(ext, "application/octet-stream"))
        remote_id = provider.upload(obj.storage_key, payload, meta)
        size = len(data)
        encrypted = encrypt
    obj.remote_id = remote_id
    obj.size = size
    obj.sha256 = sha
    obj.encrypted = encrypted
    obj.status = ObjectStatus.UPLOADED.value
    obj.attempts = 0
    obj.next_attempt_at = None
    obj.last_error = None
    obj.uploaded_at = utcnow()
    obj.verified_at = obj.uploaded_at


def _due(
    session: Session, club_id: str, statuses: tuple[str, ...], now: datetime, limit: int
) -> list[CloudObject]:
    stmt = (
        select(CloudObject)
        .where(
            CloudObject.club_id == club_id,
            CloudObject.status.in_(statuses),
            (CloudObject.next_attempt_at.is_(None)) | (CloudObject.next_attempt_at <= now),
        )
        .order_by(CloudObject.created_at)
        .limit(limit)
    )
    return list(session.scalars(stmt))


def restore_object(
    session: Session, obj: CloudObject, provider: CloudProvider, settings: Settings, env: CloudEnv
) -> str | None:
    """Download, decrypt, verify sha256 and write through ``Storage.put``. Returns an error
    code or None."""
    if not obj.remote_id:
        return "not_in_cloud"
    data = provider.download(obj.remote_id)
    assert data is not None
    if obj.encrypted:
        try:
            data = crypto.decrypt_bytes(data, files_key(settings, env))
        except crypto.WrongKey:
            return "wrong_key"
        except crypto.CryptoError:
            return "corrupted"
    if obj.sha256 and _sha256(data) != obj.sha256:
        return "checksum_mismatch"
    # Not ``put_for_row``: the file belongs to a record that is already saved (a photo, a
    # scan) and was only missing on this disk. A failed sync run must not remove it again.
    current_storage().put(obj.storage_key, data)
    obj.local_deleted = False
    return None


def _sync_account(
    session: Session,
    account: CloudAccount,
    settings: Settings,
    env: CloudEnv,
    stats: SyncStats,
    deadline: float,
) -> None:
    club_id = account.club_id
    provider = _provider(account, env, settings)
    if provider is None:
        session.commit()
        return
    row = get_settings_row(session, club_id)
    folder_club = club_name(session, club_id)
    now = utcnow()
    transferred = False
    failed = False
    try:
        # 1. restores requested by an admin
        for obj in session.scalars(
            select(CloudObject)
            .where(CloudObject.club_id == club_id, CloudObject.restore_requested.is_(True))
            .execution_options(populate_existing=True)
        ).all():
            session.commit()
            try:
                error = restore_object(session, obj, provider, settings, env)
            except NotFoundError:
                error = "remote_missing"
            except (AuthError, TransientError):
                raise  # the account-level handlers below; the request stays for the next run
            except ProviderError as e:
                error = e.code
            except ValidationFailed:
                error = "disk_full"  # StorageFull: the upload guard refused the write
            except Exception as e:
                session.rollback()
                log.error("Cloud restore failed: %s", type(e).__name__)
                error = "internal"
            obj.restore_requested = False
            obj.last_error = error[:64] if error else None
            if error is None:
                transferred = True
                stats.restored += 1
                record(
                    session, "cloud_restored", "cloud", club_id, summary=obj.area, club_id=club_id
                )
            else:
                failed = True
            session.commit()
        # 2. mirrored deletions and backup retention
        session.refresh(row)  # the settings may have changed during the restores
        _look_up_unclear_backups(session, club_id, provider, settings, env.sync_batch)
        backups_too = _apply_backup_retention(session, club_id, row, provider, settings, now)
        for obj in _due(
            session, club_id, (ObjectStatus.DELETE_PENDING.value,), now, env.sync_batch
        ):
            session.commit()
            if obj.area == BACKUPS:
                if not backups_too:
                    continue
            else:
                # Back on the disk since (a manual area queues nothing by itself), or the
                # club keeps the copies of deleted files by now.
                back = current_storage().exists(obj.storage_key)
                if back or not row.mirror_deletions:
                    _keep_copy(obj)
                    obj.local_deleted = not back
                    session.commit()
                    continue
            try:
                if obj.remote_id:
                    provider.delete(obj.remote_id)
                    transferred = True
                obj.status = ObjectStatus.DELETED.value
                obj.last_error = None
                stats.deleted += 1
            except (TransientError, ProviderError) as e:
                if isinstance(e, AuthError):
                    raise
                failed = True
                _fail(obj, e, env, utcnow())
            session.commit()
        # 3. uploads
        for obj in _due(session, club_id, (ObjectStatus.QUEUED.value,), now, env.sync_batch):
            if time.monotonic() > deadline:
                break
            try:
                _upload_one(session, obj, provider, settings, env, row, folder_club)
                if obj.status == ObjectStatus.UPLOADED:
                    transferred = True
                    stats.uploaded += 1
                else:
                    stats.failed += 1
                    failed = True
            except QuotaExceeded as e:
                failed = True
                _fail(obj, e, env, utcnow())
                account.last_error = "quota"
                stats.failed += 1
                session.commit()
                break
            except AuthError:
                obj.status = ObjectStatus.QUEUED.value
                raise
            except ProviderError as e:
                failed = True
                _fail(obj, e, env, utcnow())
                stats.failed += 1
            except crypto.CryptoError:
                failed = True
                _fail(obj, "encryption_key", env, utcnow())
                stats.failed += 1
            except Exception as e:  # never leave the row in "uploading"
                failed = True
                session.rollback()
                log.error("Cloud upload failed: %s", type(e).__name__)
                _fail(obj, "internal", env, utcnow())
                stats.failed += 1
            _save_provider_state(account, provider, settings)
            session.commit()
        # 4. quota
        checked = aware(account.quota_checked_at)
        if checked is None or not timedelta(0) <= utcnow() - checked <= QUOTA_REFRESH:
            with contextlib.suppress(TransientError, PermanentError):
                q = provider.quota()
                account.quota_used, account.quota_total = q.used, q.total
                account.quota_checked_at = utcnow()
        # A scheduler tick or a quota read alone is not a file synchronisation.
        if transferred and not failed:
            account.last_sync_at = utcnow()
        if account.last_error != "quota" or (
            transferred
            and not failed
            and session.scalar(
                select(CloudObject.id)
                .where(CloudObject.club_id == club_id, CloudObject.last_error == "quota")
                .limit(1)
            )
            is None
        ):
            account.last_error = None
    except AuthError as e:
        account.status = AccountStatus.REAUTH.value
        account.last_error = e.code[:64]
        log.warning("Cloud account of a club needs to be connected again (%s)", e.code)
    except TransientError as e:
        account.last_error = e.code[:64]
    finally:
        _save_provider_state(account, provider, settings)
        session.commit()
        close = getattr(provider, "close", None)
        if close:
            close()


def _copy_is_there(
    session: Session, obj: CloudObject, provider: CloudProvider, settings: Settings
) -> bool:
    """Look for the copy in the cloud. When it is not there the row says so: queued again
    when the file is here, finished when the file was deleted on purpose, else an error.

    The other job may finish the row while the cloud is asked: it is then left alone, and
    the answer is no longer about it (False)."""
    session.commit()
    status, remote_id = obj.status, obj.remote_id
    there = bool(remote_id) and provider.exists(str(remote_id))
    session.refresh(obj)
    if (obj.status, obj.remote_id) != (status, remote_id):
        return False
    values: dict[str, Any]
    if there:
        values = {"verified_at": utcnow()}
        if _unconfirmed(obj):
            values["last_error"] = None
    else:
        local = (
            (settings.backups_dir / obj.storage_key.rsplit("/", 1)[-1]).is_file()
            if obj.area == BACKUPS
            else current_storage().exists(obj.storage_key)
        )
        values = {"attempts": 0, "next_attempt_at": None, "last_error": None}
        if local:
            values |= {"status": ObjectStatus.QUEUED.value, "remote_id": None}
        elif obj.local_deleted:
            values["status"] = ObjectStatus.DELETED.value
        else:
            values |= {"status": ObjectStatus.ERROR.value, "last_error": REMOTE_MISSING}
    session.execute(
        update(CloudObject)
        .where(
            CloudObject.id == obj.id,
            CloudObject.status == status,
            CloudObject.remote_id == remote_id,
        )
        .values(**values)
        .execution_options(synchronize_session=False)
    )
    session.refresh(obj)
    return there


def _unconfirmed(obj: CloudObject) -> bool:
    return (obj.last_error or "").startswith(UNCONFIRMED)


def _keep_copy(obj: CloudObject) -> None:
    obj.status, obj.last_error = ObjectStatus.UPLOADED.value, None
    obj.attempts, obj.next_attempt_at = 0, None


def _look_up_unclear_backups(
    session: Session, club_id: str, provider: CloudProvider, settings: Settings, limit: int
) -> None:
    """Version 1.5.0 left ``local_missing`` on a backup whose copy may be in the cloud or
    not: only the cloud knows. Each such row is looked up once."""
    for obj in session.scalars(
        select(CloudObject)
        .where(
            CloudObject.club_id == club_id,
            CloudObject.area == BACKUPS,
            CloudObject.status == ObjectStatus.ERROR.value,
            CloudObject.last_error == LOCAL_MISSING,
            CloudObject.remote_id.is_not(None),
        )
        .limit(limit)
    ).all():
        try:
            if _copy_is_there(session, obj, provider, settings):
                _keep_copy(obj)
        except AuthError:
            raise
        except TransientError:
            return  # the next run asks again
        except ProviderError:
            continue
    session.commit()


def _apply_backup_retention(
    session: Session,
    club_id: str,
    row: CloudSettings,
    provider: CloudProvider,
    settings: Settings,
    now: datetime,
) -> bool:
    """Order the deletion of the backups beyond the retention. False: no backup may be
    deleted in this run, because the copies to keep were not all found in the cloud."""
    copies = list(
        session.scalars(
            select(CloudObject).where(
                CloudObject.club_id == club_id,
                CloudObject.area == BACKUPS,
                CloudObject.status.in_(
                    (ObjectStatus.UPLOADED.value, ObjectStatus.DELETE_PENDING.value)
                ),
            )
        )
    )
    keep = 1 if row.backups_mode == BackupMode.LATEST else row.backups_keep
    if row.backups_mode == BackupMode.OFF:
        keep = len(copies)
    wanted: list[CloudObject] = []
    surplus: list[CloudObject] = []
    for obj, wrong_date in _newest_first(copies, now):
        up = aware(obj.uploaded_at)
        if wrong_date and (up is None or up > now):
            obj.uploaded_at = now  # noticed now: backups made from here on are newer
        if keep <= 0:
            surplus.append(obj)
            continue
        wanted.append(obj)
        keep -= not wrong_date
    for obj in copies:
        if _unconfirmed(obj) and (not surplus or obj in surplus):
            obj.last_error = None  # nothing waits for this copy any more
    for obj in wanted:
        if obj.status == ObjectStatus.DELETE_PENDING:  # the club keeps more by now
            _keep_copy(obj)
    session.commit()
    if not any(
        obj.status == ObjectStatus.UPLOADED or (aware(obj.next_attempt_at) or now) <= now
        for obj in surplus
    ):
        return True  # nothing to delete in this run
    if not _all_there(session, wanted, provider, settings, now):
        return False
    for obj in surplus:
        if obj.status == ObjectStatus.UPLOADED:
            obj.status = ObjectStatus.DELETE_PENDING.value
            obj.attempts, obj.next_attempt_at = 0, None
    return True


def _all_there(
    session: Session,
    wanted: list[CloudObject],
    provider: CloudProvider,
    settings: Settings,
    now: datetime,
) -> bool:
    """The newest copies are asked about each time, the older ones when the daily check has
    not seen them lately; what does not fit into a run is left for the next one."""
    calls = 0
    for i, obj in enumerate(wanted):
        seen = aware(obj.verified_at)
        if i >= CONFIRM_NEWEST and seen is not None and now - seen < CONFIRM_AGE:
            continue
        if calls >= CONFIRM_CALLS:
            return False
        calls += 1
        try:
            if not _copy_is_there(session, obj, provider, settings):
                return False
        except AuthError:
            raise
        except ProviderError as e:
            log.warning("Cloud retention waits: a kept copy is not confirmed (%s)", e.code)
            if not isinstance(e, TransientError):
                obj.last_error = UNCONFIRMED
            elif not _unconfirmed(obj):
                obj.last_error = unconfirmed_since(now)
            session.commit()
            return False
    session.commit()
    return True


def _newest_first(copies: list[CloudObject], now: datetime) -> list[tuple[CloudObject, bool]]:
    """Backups with the newest first, and whether the date in the name is wrong: later than
    the upload, or than today. The clock of the server was ahead then; such a copy counts as
    made when it was uploaded, at the latest now. How it compares with the others of that
    time is not known, so it takes no place among the copies to keep."""
    ranked = []
    for obj in copies:
        up = min(aware(obj.uploaded_at) or now, now)
        made = moment_of(obj.storage_key.rsplit("/", 1)[-1]) or up
        wrong = made > up + CLOCK_SLACK
        ranked.append((up if wrong else made, obj.storage_key, obj, wrong))
    ranked.sort(key=lambda r: (r[0], r[1]), reverse=True)
    return [(obj, wrong) for _at, _key, obj, wrong in ranked]


def run_sync(
    session: Session, settings: Settings | None = None, env: CloudEnv | None = None
) -> SyncStats:
    settings = settings or storage_settings()
    env = env or cloud_env()
    stats = SyncStats()
    # The job never runs twice at once, so "uploading" here is left over from a run that
    # was interrupted (restart, crash): give those rows back to the queue.
    session.execute(
        update(CloudObject)
        .where(CloudObject.status == ObjectStatus.UPLOADING.value)
        .values(status=ObjectStatus.QUEUED.value)
    )
    session.commit()
    stats.queued = ingest_spool(session, settings)  # after it: a file may be deleted since
    deadline = time.monotonic() + SYNC_TIME_BUDGET_SECONDS
    for account_id in session.scalars(select(CloudAccount.id)).all():
        try:
            # Load fresh: a connect thread or an admin may have changed it meanwhile.
            account = session.get(CloudAccount, account_id, populate_existing=True)
            if account is None:
                continue
            if not ModuleAccess(session, account.club_id).is_enabled(MODULE):
                continue
            if account.status == AccountStatus.CONNECTING:
                _connect_step(session, account, settings, env)
                continue
            if account.status != AccountStatus.CONNECTED or not env.google_configured:
                continue
            _sync_account(session, account, settings, env, stats, deadline)
        except Exception as e:  # one club must not stop the others
            session.rollback()
            log.error("Cloud sync of a club failed: %s", type(e).__name__)
            partly_failed(e)
    return stats


# ---- verify ------------------------------------------------------------------------------


def run_verify(
    session: Session, settings: Settings | None = None, env: CloudEnv | None = None
) -> int:
    """Re-queue uploaded copies that disappeared from the cloud and local files of automatic
    areas without a copy. Returns the number of re-queued objects."""
    settings = settings or storage_settings()
    env = env or cloud_env()
    n = 0
    for account_id in session.scalars(select(CloudAccount.id)).all():
        account = session.get(CloudAccount, account_id, populate_existing=True)
        if account is None:
            continue
        if account.status != AccountStatus.CONNECTED or not env.google_configured:
            continue
        if not ModuleAccess(session, account.club_id).is_enabled(MODULE):
            continue
        provider = _provider(account, env, settings)
        if provider is None:
            session.commit()
            continue
        try:
            ids = session.scalars(
                select(CloudObject.id).where(
                    CloudObject.club_id == account.club_id,
                    CloudObject.status == ObjectStatus.UPLOADED.value,
                )
            ).all()
            for object_id in ids:
                # Read again: the check takes long, and cloud.sync goes on meanwhile.
                obj = session.get(CloudObject, object_id, populate_existing=True)
                if obj is None or obj.status != ObjectStatus.UPLOADED:
                    continue
                try:
                    if not _copy_is_there(session, obj, provider, settings):
                        n += obj.status == ObjectStatus.QUEUED
                except PermanentError as e:  # of this copy only
                    log.warning("Cloud verify: a copy was not checked (%s)", e.code)
                    partly_failed(e)
            n += _reconcile_auto(session, account.club_id, settings)
        except AuthError as e:
            account.status, account.last_error = AccountStatus.REAUTH.value, e.code[:64]
        except TransientError as e:
            account.last_error = e.code[:64]
        except Exception as e:  # one club must not stop the others
            session.rollback()
            log.error("Cloud verify of a club failed: %s", type(e).__name__)
            partly_failed(e)
        finally:
            _save_provider_state(account, provider, settings)
            session.commit()
    return n


def _reconcile_auto(session: Session, club_id: str, settings: Settings) -> int:
    row = get_settings_row(session, club_id)
    n = 0
    for area in BY_KEY:
        mode, _enc = area_config(row, area)
        if mode != AreaMode.AUTO:
            continue
        folder = settings.uploads_dir / club_id / area
        if not folder.is_dir():
            continue
        known = set(
            session.scalars(
                select(CloudObject.storage_key).where(
                    CloudObject.club_id == club_id, CloudObject.area == area
                )
            )
        )
        for path in folder.iterdir():
            key = f"{club_id}/{area}/{path.name}"
            if path.is_file() and path.suffix != ".tmp" and key not in known:
                session.add(
                    CloudObject(
                        club_id=club_id, storage_key=key, area=area, status="queued", attempts=0
                    )
                )
                n += 1
    return n


# ---- device flow ---------------------------------------------------------------------------


def _connect_step(
    session: Session, account: CloudAccount, settings: Settings, env: CloudEnv
) -> bool:
    """One step of the device flow. Returns True when finished (connected or failed)."""
    provider = make_provider(env)
    secret = settings.resolved_secret_key()
    try:
        if not account.device_code_blob:
            code = provider.start_device_flow()
            account.device_code_blob = crypto.seal_token(code.device_code, secret)
            account.user_code = code.user_code
            account.verification_url = code.verification_url
            account.device_expires_at = utcnow() + timedelta(seconds=code.expires_in)
            account.poll_interval = max(1, code.interval)
            session.commit()
            return False
        expires = aware(account.device_expires_at)
        if expires is not None and utcnow() > expires:
            account.status, account.last_error = AccountStatus.ERROR.value, "expired_token"
            account.device_code_blob = None
            session.commit()
            return True
        try:
            tokens = provider.poll_device_flow(crypto.open_token(account.device_code_blob, secret))
        except Pending as p:
            if p.slow_down:
                account.poll_interval = min(60, account.poll_interval + 5)
                session.commit()
            return False
        store_tokens(account, tokens, settings)
        account.device_code_blob = None
        account.user_code = None
        account.verification_url = None
        account.status = AccountStatus.CONNECTED.value
        account.connected_at = utcnow()
        account.last_error = None
        with contextlib.suppress(ProviderError):
            previous_email = account.account_email
            account.account_email = provider.account_email()
            if previous_email and previous_email != account.account_email:
                # Reconnected with another Google account: its Drive has none of the cached
                # folders, so look them up (or create them) again.
                account.folder_ids = {}
                account.last_sync_at = None
            q = provider.quota()
            account.quota_used, account.quota_total = q.used, q.total
            account.quota_checked_at = utcnow()
        _save_provider_state(account, provider, settings)
        record(
            session,
            "cloud_connected",
            "cloud",
            account.club_id,
            summary=account.provider,
            club_id=account.club_id,
        )
        session.commit()
        return True
    except AuthError as e:
        account.status, account.last_error = AccountStatus.ERROR.value, e.code[:64]
        account.device_code_blob = None
        session.commit()
        return True
    except TransientError:
        return False
    except ProviderError as e:
        account.status, account.last_error = AccountStatus.ERROR.value, e.code[:64]
        account.device_code_blob = None
        session.commit()
        return True
    except crypto.CryptoError:
        account.status, account.last_error = AccountStatus.ERROR.value, "token_unreadable"
        session.commit()
        return True
    finally:
        close = getattr(provider, "close", None)
        if close:
            close()


def connect_worker(club_id: str, settings: Settings, *, max_seconds: float = 1900) -> None:
    """Thread body: run the device flow until connected, denied or expired."""
    env = cloud_env()
    started = time.monotonic()
    while time.monotonic() - started < max_seconds:
        session = get_db().session()
        try:
            account = session.scalar(select(CloudAccount).where(CloudAccount.club_id == club_id))
            if account is None or account.status != AccountStatus.CONNECTING:
                return
            if _connect_step(session, account, settings, env):
                return
            interval = account.poll_interval or 5
        except Exception as e:
            log.error("Cloud connect worker failed: %s", type(e).__name__)
            return
        finally:
            session.close()
        time.sleep(interval)


def start_connect_worker(club_id: str, settings: Settings) -> None:
    launch(lambda: connect_worker(club_id, settings))


def revoke_in_background(tokens: Any) -> None:
    if tokens is None:
        return

    def run() -> None:
        provider = make_provider(cloud_env())
        try:
            provider.connect(tokens)
            provider.disconnect()
        except Exception as e:
            log.warning("Cloud token revoke failed: %s", type(e).__name__)
        finally:
            close = getattr(provider, "close", None)
            if close:
                close()

    launch(run)


# ---- disaster recovery (CLI) -----------------------------------------------------------------


def restore_missing(
    session: Session, settings: Settings, env: CloudEnv | None = None
) -> dict[str, int]:
    """Download every uploaded copy whose local file is missing (all clubs)."""
    env = env or cloud_env()
    counts = {"restored": 0, "failed": 0, "present": 0, "reconnect": 0}
    for account in session.scalars(select(CloudAccount)).all():
        if account.status == AccountStatus.REAUTH:
            counts["reconnect"] += 1
            continue
        if account.status != AccountStatus.CONNECTED:
            continue
        provider = _provider(account, env, settings)
        if provider is None:
            # Typical after a restore on a new disk with only SCM_CLOUD_ENCRYPTION_KEY set:
            # the tokens were sealed with the old app secret. Keep the "reauth" state.
            session.commit()
            counts["reconnect"] += 1
            continue
        try:
            for obj in session.scalars(
                select(CloudObject).where(
                    CloudObject.club_id == account.club_id,
                    CloudObject.area != BACKUPS,
                    CloudObject.status == ObjectStatus.UPLOADED.value,
                    CloudObject.local_deleted.is_(False),
                )
            ).all():
                if current_storage().exists(obj.storage_key):
                    counts["present"] += 1
                    continue
                try:
                    error = restore_object(session, obj, provider, settings, env)
                except ProviderError as e:
                    error = e.code
                if error:
                    obj.last_error = error[:64]
                    counts["failed"] += 1
                else:
                    counts["restored"] += 1
                session.commit()
            record(
                session,
                "cloud_restore_missing",
                "cloud",
                account.club_id,
                summary=f"restored={counts['restored']}",
                club_id=account.club_id,
            )
        finally:
            _save_provider_state(account, provider, settings)
            session.commit()
    return counts


def _backup_name(remote: str) -> str | None:
    """The local name of a backup in the cloud: ``….zip.enc`` was encrypted for the cloud,
    ``….scmenc`` is an encrypted backup sent as it is. None: not a backup (the name comes
    from the cloud and becomes a file name here)."""
    name = remote.removesuffix(".enc")
    if not is_valid_backup_name(name) or name.endswith(SEALED_SUFFIX) != (name == remote):
        return None
    return name


def fetch_backup(
    session: Session, settings: Settings, name: str | None = None, env: CloudEnv | None = None
) -> str:
    """Download (and decrypt) a backup from the cloud into ``data/backups``."""
    env = env or cloud_env()
    stmt = select(CloudObject).where(
        CloudObject.area == BACKUPS, CloudObject.status == ObjectStatus.UPLOADED.value
    )
    if name:
        stmt = stmt.where(CloudObject.storage_key == f"backups/{name}")
    found: tuple[CloudObject, CloudAccount, CloudProvider] | None = None
    for obj, _wrong_date in _newest_first(list(session.scalars(stmt)), utcnow()):
        if not obj.remote_id:
            continue
        account = session.scalar(select(CloudAccount).where(CloudAccount.club_id == obj.club_id))
        if account is None:
            raise SystemExit("The club's cloud account is not connected.")
        provider = _provider(account, env, settings)
        if provider is None:
            raise SystemExit("Cloud tokens unreadable: connect the cloud again.")
        if provider.exists(obj.remote_id):
            found = obj, account, provider
            break
        _save_provider_state(account, provider, settings)
    if found is None:
        # A fresh installation after a disk loss has no records: look in the cloud itself.
        return _fetch_backup_by_listing(session, settings, name, env)
    obj, account, provider = found
    assert obj.remote_id
    target_name = obj.storage_key.rsplit("/", 1)[-1]
    settings.backups_dir.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=settings.backups_dir, prefix=".cloud-") as tmp:
        enc = Path(tmp) / "download.enc"
        provider.download(obj.remote_id, enc)
        plain = Path(tmp) / target_name
        if target_name.endswith(SEALED_SUFFIX):  # opens with the recovery key, not here
            os.replace(enc, plain)
        else:
            crypto.decrypt_file(enc, plain, files_key(settings, env))
        if obj.sha256 and _sha256_file(plain) != obj.sha256:
            raise SystemExit("Checksum mismatch: the downloaded backup is damaged.")
        os.replace(plain, settings.backups_dir / target_name)
    _save_provider_state(account, provider, settings)
    session.commit()
    return target_name


def _check_sealed(settings: Settings, path: Path, size: int | None) -> None:
    """A downloaded encrypted backup of which no checksum is on record: as long as the
    provider says, and whole when this server has its key (else ``backup check``)."""
    if size is not None and path.stat().st_size != size:
        raise SystemExit("The downloaded backup is incomplete: try again.")
    try:
        verify_backup(path, settings=settings)
    except BackupKeyNeeded as e:
        print(
            f"The backup was not checked: this server does not have its key (number {e.needed}). "
            f"Check it with: python -m app.cli backup check {path.name}",
            file=sys.stderr,
        )
    except BackupError as e:
        raise SystemExit(str(e)) from None


def _fetch_backup_by_listing(
    session: Session, settings: Settings, name: str | None, env: CloudEnv
) -> str:
    accounts = [
        a
        for a in session.scalars(
            select(CloudAccount).order_by(CloudAccount.connected_at.nulls_first())
        ).all()
        if a.status == AccountStatus.CONNECTED
    ]
    if not accounts:
        raise SystemExit(
            "No cloud account is connected: connect it in the club settings "
            "(user menu in the top bar) first."
        )
    settings.backups_dir.mkdir(parents=True, exist_ok=True)
    for account in accounts:
        provider = _provider(account, env, settings)
        if provider is None:
            continue
        try:
            found = [
                f
                for f in provider.list_files((ROOT_FOLDER, "backups"))
                if _backup_name(f.name) is not None and name in (None, _backup_name(f.name))
            ]
            if not found:
                continue
            remote = max(found, key=lambda f: f.name)  # names sort by time
            target_name = _backup_name(remote.name) or ""
            with tempfile.TemporaryDirectory(dir=settings.backups_dir, prefix=".cloud-") as tmp:
                enc = Path(tmp) / "download.enc"
                provider.download(remote.id, enc)
                plain = Path(tmp) / target_name
                try:
                    if target_name.endswith(SEALED_SUFFIX):
                        os.replace(enc, plain)
                        _check_sealed(settings, plain, remote.size)
                    else:
                        crypto.decrypt_file(enc, plain, files_key(settings, env))
                except crypto.WrongKey:
                    raise SystemExit(
                        "Wrong encryption key: set SCM_CLOUD_ENCRYPTION_KEY to the exported key."
                    ) from None
                os.replace(plain, settings.backups_dir / target_name)
            return target_name
        finally:
            _save_provider_state(account, provider, settings)
            session.commit()
            close = getattr(provider, "close", None)
            if close:
                close()
    raise SystemExit("No backup found in the cloud.")
