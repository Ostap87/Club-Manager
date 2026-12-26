"""Cloud copies: settings, connection state, queueing and status. No network I/O here:
web requests only change rows; ``sync.py`` (jobs and the connect thread) talks to the cloud.

What happens to the copy of a file (``CloudObject.status``):

====================  ==============================  =========================================
from                  when                            to
====================  ==============================  =========================================
(none), deleted       new file, "upload", "all"       queued
queued                the copy is made                uploading, then uploaded
queued                it fails                        queued (a later try) or error
uploading             the run was interrupted         queued
uploaded              the file is deleted here,       delete_pending; without "mirror deletions"
                      "mirror deletions" is on        it stays uploaded: the copy is kept
uploaded              a backup beyond the retention   delete_pending
uploaded              "restore"                       uploaded, done or failed (``last_error``):
                                                      the button is there again
uploaded              the copy is not in the cloud    queued when the file is here; deleted when
                                                      it was deleted on purpose; else error
delete_pending        the copy is deleted             deleted
delete_pending        it fails                        delete_pending (a later try) or error
delete_pending        the file is here again          uploaded (automatic area: queued)
delete_pending        "mirror deletions" is off now;  uploaded: the copy is kept
                      a backup is wanted again
queued, error         the file is deleted here        deleted; delete_pending when an older copy
                                                      is in the cloud and deletions are mirrored
queued,               the access is lost              the same, until the cloud is connected
delete_pending
error                 "repeat"                        see :meth:`CloudService._repeat`
error of a backup,    the job looks for the copy      uploaded when it is there, else as above
``local_missing``     (a row of version 1.5.0)
====================  ==============================  =========================================

The retention deletes a backup only after the copies it keeps were found in the cloud
(``sync._apply_backup_retention``); when the cloud does not say, ``last_error`` of the kept
copy does (``UNCONFIRMED``), and :func:`standing_retention` tells the club.

An error does not say in ``status`` what failed: ``CloudObject.delete_failed`` does.
"""

from __future__ import annotations

import logging
import threading
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any, cast

import httpx
from sqlalchemy import CursorResult, func, select, update
from sqlalchemy.orm import Session

from app.core.audit.service import record
from app.core.config import Settings
from app.core.context import ClubContext
from app.core.db import utcnow
from app.core.errors import ValidationFailed
from app.core.models import Club
from app.core.rbac.service import PermissionDenied, PermissionService
from app.core.storage import Storage, storage_settings
from app.core.storage.space import QuotaInfo
from app.core.tenancy import NotFound
from app.modules.cloud import crypto
from app.modules.cloud.areas import BACKUPS, BY_KEY, available_areas, can_read_key, is_sensitive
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
from app.modules.cloud.provider import CloudProvider, Tokens
from app.modules.cloud.settings import CloudEnv

log = logging.getLogger("scm.cloud")

RESOURCE = "cloud"
MODULE = "cloud"
PROVIDER_GOOGLE = "google_drive"
ROOT_FOLDER = "Sport Club Manager"
UNCONFIRMED_AFTER = timedelta(hours=24)  # so long it may be a passing trouble of Google

# Test hooks: an httpx transport for the provider and how connect workers are started.
http_transport: httpx.BaseTransport | None = None
connect_launcher: Callable[[Callable[[], None]], None] | None = None


def aware(value: datetime | None) -> datetime | None:
    if value is not None and value.tzinfo is None:
        return value.replace(tzinfo=UTC)
    return value


def cloud_env() -> CloudEnv:
    return CloudEnv()


def app_secret(settings: Settings | None = None) -> str:
    return (settings or storage_settings()).resolved_secret_key()


def files_key(settings: Settings | None = None, env: CloudEnv | None = None) -> bytes:
    env = env or cloud_env()
    return crypto.file_key(app_secret(settings), env.encryption_key)


def make_provider(env: CloudEnv, account: CloudAccount | None = None) -> CloudProvider:
    from app.modules.cloud.google import GoogleDriveProvider

    return GoogleDriveProvider(
        env.google_client_id,
        env.google_client_secret,
        timeout=env.http_timeout_seconds,
        transport=http_transport,
        folder_cache=dict(account.folder_ids or {}) if account else None,
    )


def launch(fn: Callable[[], None]) -> None:
    """Run ``fn`` outside the request (a daemon thread; tests replace the launcher)."""
    if connect_launcher is not None:
        connect_launcher(fn)
        return
    threading.Thread(target=fn, name="scm-cloud-worker", daemon=True).start()


# ---- rows --------------------------------------------------------------------------------


def get_account(session: Session, club_id: str) -> CloudAccount | None:
    return session.scalar(select(CloudAccount).where(CloudAccount.club_id == club_id))


def connected_account(session: Session, club_id: str) -> CloudAccount | None:
    acc = get_account(session, club_id)
    return acc if acc is not None and acc.status == AccountStatus.CONNECTED else None


def find_settings_row(session: Session, club_id: str) -> CloudSettings | None:
    """Read only (page rendering): no row means defaults."""
    return session.scalar(select(CloudSettings).where(CloudSettings.club_id == club_id))


def get_settings_row(session: Session, club_id: str) -> CloudSettings:
    row = find_settings_row(session, club_id)
    if row is None:
        row = CloudSettings(
            club_id=club_id,
            areas={},
            mirror_deletions=False,
            backups_mode=BackupMode.OFF.value,
            backups_keep=7,
        )
        session.add(row)
        session.flush()
    return row


def area_config(row: CloudSettings | None, area: str) -> tuple[str, bool]:
    """(mode, encrypt) of an area; defaults: off, encrypted when sensitive."""
    if area == BACKUPS:
        return (row.backups_mode if row else BackupMode.OFF.value), True
    cfg = (row.areas or {}).get(area, {}) if row else {}
    mode = cfg.get("mode", AreaMode.OFF.value)
    if mode not in {m.value for m in AreaMode}:
        mode = AreaMode.OFF.value
    encrypt = cfg.get("encrypt")
    return mode, bool(is_sensitive(area) if encrypt is None else encrypt)


def read_tokens(account: CloudAccount, settings: Settings | None = None) -> Tokens | None:
    if not account.token_blob:
        return None
    try:
        return Tokens.from_json(crypto.open_token(account.token_blob, app_secret(settings)))
    except (crypto.CryptoError, ValueError, KeyError):
        return None


def store_tokens(account: CloudAccount, tokens: Tokens, settings: Settings | None = None) -> None:
    account.token_blob = crypto.seal_token(tokens.to_json(), app_secret(settings))


def quota_info(session: Session, club_id: str) -> QuotaInfo | None:
    """``storage.quota`` extension point: cached numbers of the connected cloud."""
    acc = connected_account(session, club_id)
    if acc is None or acc.quota_used is None:
        return None
    checked = aware(acc.quota_checked_at)
    return QuotaInfo(
        provider_label_key=f"cloud.provider.{acc.provider}",
        used=int(acc.quota_used),
        total=int(acc.quota_total) if acc.quota_total else None,
        checked_at=checked.timestamp() if checked else None,
        account=acc.account_email,
    )


def unconfirmed_since(moment: datetime) -> str:
    return f"{UNCONFIRMED} since {moment.astimezone(UTC):%Y-%m-%dT%H:%M}"


def standing_retention(session: Session, club_id: str) -> CloudObject | None:
    """The backup because of which old ones are not deleted, when somebody should know:
    the cloud refuses to say whether it is there, or has not answered for a day."""
    now = utcnow()
    for obj in session.scalars(
        select(CloudObject)
        .where(
            CloudObject.club_id == club_id,
            CloudObject.area == BACKUPS,
            CloudObject.status == ObjectStatus.UPLOADED.value,
            CloudObject.last_error.startswith(UNCONFIRMED),
        )
        .order_by(CloudObject.storage_key)
    ):
        since = (obj.last_error or "").removeprefix(UNCONFIRMED).removeprefix(" since ")
        if (
            not since
            or now - datetime.fromisoformat(since).replace(tzinfo=UTC) >= UNCONFIRMED_AFTER
        ):
            return obj
    return None


# ---- service -----------------------------------------------------------------------------


@dataclass
class AreaRow:
    key: str
    sensitive: bool
    mode: str
    encrypt: bool
    uploaded: int = 0
    queued: int = 0
    errors: int = 0
    delete_errors: int = 0  # of them: copies that could not be deleted


@dataclass
class RetryResult:
    """What "repeat" did with the errors, in files."""

    errors: int = 0  # all that were found
    repeated: int = 0  # the job does it again
    kept: int = 0  # the copy stays in the cloud
    closed: int = 0  # neither the file nor a copy is left, and nobody misses it
    lost: int = 0  # the same, but nobody deleted the file: the error stays

    @property
    def message(self) -> tuple[str, str]:
        """Level and text key of the message on the page."""
        if self.repeated:
            return "success", "cloud.flash.retry_kept" if self.kept else "cloud.flash.retry"
        if self.kept:
            return "success", "cloud.flash.kept"
        if self.closed:
            return "success", "cloud.flash.closed"
        return "info", "cloud.flash.no_retry" if self.lost else "cloud.flash.no_errors"


class CloudService:
    def __init__(self, session: Session, ctx: ClubContext) -> None:
        self.session = session
        self.ctx = ctx
        self.perms = PermissionService(session, ctx.actor)

    @property
    def is_admin(self) -> bool:
        return self.ctx.actor.is_admin

    def require_admin(self) -> None:
        if not self.is_admin:
            raise PermissionDenied("admin")

    def require_read(self) -> None:
        if not self.is_admin:
            self.perms.require(f"{RESOURCE}.read")

    def _audit(self, action: str, summary: str | None = None, **changes: Any) -> None:
        record(
            self.session,
            action,
            "cloud",
            self.ctx.club_id,
            summary=summary,
            changes=changes or None,
            club_id=self.ctx.club_id,
        )

    # ---- state ----------------------------------------------------------------------

    def account(self) -> CloudAccount | None:
        return get_account(self.session, self.ctx.club_id)

    def settings_row(self) -> CloudSettings:
        return get_settings_row(self.session, self.ctx.club_id)

    def area_rows(self) -> list[AreaRow]:
        row = self.settings_row()
        counts: dict[tuple[str, str], int] = {
            (str(a), str(s)): int(n)
            for a, s, n in self.session.execute(
                select(CloudObject.area, CloudObject.status, func.count())
                .where(CloudObject.club_id == self.ctx.club_id)
                .group_by(CloudObject.area, CloudObject.status)
            )
        }
        deletions: dict[str, int] = {
            str(a): int(n)
            for a, n in self.session.execute(
                select(CloudObject.area, func.count())
                .where(CloudObject.club_id == self.ctx.club_id, CloudObject.delete_failed)
                .group_by(CloudObject.area)
            )
        }
        out = []
        for a in available_areas(self.session, self.ctx.club_id):
            mode, encrypt = area_config(row, a.key)
            r = AreaRow(a.key, a.sensitive, mode, encrypt)
            r.uploaded = counts.get((a.key, ObjectStatus.UPLOADED.value), 0)
            r.queued = counts.get((a.key, ObjectStatus.QUEUED.value), 0) + counts.get(
                (a.key, ObjectStatus.UPLOADING.value), 0
            )
            r.errors = counts.get((a.key, ObjectStatus.ERROR.value), 0)
            r.delete_errors = deletions.get(a.key, 0)
            out.append(r)
        return out

    def backup_counts(self) -> dict[str, int]:
        rows = self.session.execute(
            select(CloudObject.status, func.count())
            .where(CloudObject.club_id == self.ctx.club_id, CloudObject.area == BACKUPS)
            .group_by(CloudObject.status)
        )
        return {str(s): int(n) for s, n in rows}

    def recent_errors(self, limit: int = 10) -> list[CloudObject]:
        stmt = (
            select(CloudObject)
            .where(
                CloudObject.club_id == self.ctx.club_id,
                CloudObject.status == ObjectStatus.ERROR.value,
            )
            .order_by(CloudObject.updated_at.desc())
            .limit(limit)
        )
        return list(self.session.scalars(stmt))

    def missing_locally(self, storage: Any, limit: int = 50) -> list[CloudObject]:
        """Uploaded copies whose local file is gone (not deleted on purpose)."""
        stmt = (
            select(CloudObject)
            .where(
                CloudObject.club_id == self.ctx.club_id,
                CloudObject.area != BACKUPS,
                CloudObject.status == ObjectStatus.UPLOADED.value,
                CloudObject.local_deleted.is_(False),
            )
            .order_by(CloudObject.uploaded_at.desc().nulls_last())
        )
        out = []
        for obj in self.session.scalars(stmt):
            if not storage.exists(obj.storage_key):
                out.append(obj)
                if len(out) >= limit:
                    break
        return out

    # ---- settings -------------------------------------------------------------------

    def save_settings(self, raw: dict[str, Any]) -> CloudSettings:
        """``raw``: ``areas`` {area: {mode, encrypt, confirm_plain}}, ``mirror_deletions``,
        ``backups_mode``, ``backups_keep``. Turning encryption off for a sensitive area
        needs ``confirm_plain``. Backup settings: super-admin only."""
        self.require_admin()
        row = self.settings_row()
        errors: dict[str, str] = {}
        areas = dict(row.areas or {})
        areas_before: dict[str, Any] = {}
        areas_after: dict[str, Any] = {}
        changed: dict[str, Any] = {}
        allowed = {a.key for a in available_areas(self.session, self.ctx.club_id)}
        for area, cfg in (raw.get("areas") or {}).items():
            if area not in allowed or not isinstance(cfg, dict):
                continue
            mode = str(cfg.get("mode", AreaMode.OFF.value))
            if mode not in {m.value for m in AreaMode}:
                errors[f"mode_{area}"] = "cloud.error.mode"
                continue
            encrypt = bool(cfg.get("encrypt"))
            if is_sensitive(area) and not encrypt and not cfg.get("confirm_plain"):
                old = area_config(row, area)[1]
                if old:  # switching off needs the confirmation
                    errors[f"encrypt_{area}"] = "cloud.error.confirm_plain"
                    continue
            before = area_config(row, area)
            areas[area] = {"mode": mode, "encrypt": encrypt}
            if before != (mode, encrypt):
                areas_before[area] = {"mode": before[0], "encrypt": before[1]}
                areas_after[area] = areas[area]
        if "mirror_deletions" in raw:
            value = bool(raw["mirror_deletions"])
            if value != row.mirror_deletions:
                changed["mirror_deletions"] = [row.mirror_deletions, value]
            row.mirror_deletions = value
        if "backups_mode" in raw or "backups_keep" in raw:
            if not self.ctx.actor.is_superadmin:
                raise PermissionDenied("superadmin")
            mode = str(raw.get("backups_mode", row.backups_mode))
            if mode not in {m.value for m in BackupMode}:
                errors["backups_mode"] = "cloud.error.mode"
            else:
                try:
                    keep = int(raw.get("backups_keep", row.backups_keep))
                except (TypeError, ValueError):
                    keep = -1
                if not 1 <= keep <= 365:
                    errors["backups_keep"] = "cloud.error.keep"
                else:
                    if (mode, keep) != (row.backups_mode, row.backups_keep):
                        changed["backups"] = [
                            {"mode": row.backups_mode, "keep": row.backups_keep},
                            {"mode": mode, "keep": keep},
                        ]
                    row.backups_mode, row.backups_keep = mode, keep
        if errors:
            raise ValidationFailed(errors)
        row.areas = areas
        if areas_after:
            changed["areas"] = [areas_before, areas_after]
        if changed:
            self._audit("cloud_settings_changed", **changed)
        return row

    # ---- connect / disconnect -------------------------------------------------------

    def start_connect(self, env: CloudEnv) -> CloudAccount:
        self.require_admin()
        if not env.google_configured:
            raise ValidationFailed({"_": "cloud.error.not_configured"})
        acc = self.account()
        if acc is not None and acc.status == AccountStatus.CONNECTED:
            raise ValidationFailed({"_": "cloud.error.already_connected"})
        if acc is not None and acc.status == AccountStatus.CONNECTING and acc.device_code_blob:
            expires = aware(acc.device_expires_at)
            if expires is not None and utcnow() < expires:
                # A code is already waiting for approval: a second flow would replace it.
                raise ValidationFailed({"_": "cloud.error.already_connecting"})
        if acc is None:
            acc = CloudAccount(club_id=self.ctx.club_id, provider=PROVIDER_GOOGLE, folder_ids={})
            self.session.add(acc)
        acc.provider = PROVIDER_GOOGLE
        acc.status = AccountStatus.CONNECTING.value
        acc.device_code_blob = None
        acc.user_code = None
        acc.verification_url = None
        acc.device_expires_at = None
        acc.last_error = None
        acc.connected_by = self.ctx.actor.user_id
        self.session.flush()
        self._audit("cloud_connect_requested", summary=PROVIDER_GOOGLE)
        return acc

    def cancel_connect(self) -> None:
        self.require_admin()
        acc = self.account()
        if acc is not None and acc.status != AccountStatus.CONNECTED:
            self.session.delete(acc)
            self._audit("cloud_connect_cancelled", summary=acc.provider)

    def disconnect(self) -> Tokens | None:
        """Forget the tokens; returns them so the caller can revoke them off-request."""
        self.require_admin()
        acc = self.account()
        if acc is None:
            raise NotFound("cloud account")
        tokens = read_tokens(acc)
        self.session.delete(acc)
        self._audit("cloud_disconnected", summary=acc.provider)
        return tokens

    # ---- queueing -------------------------------------------------------------------

    def can_request_uploads(self) -> bool:
        return self.is_admin or self.perms.can(f"{RESOURCE}.update")

    def object_for(self, key: str) -> CloudObject | None:
        return self.session.scalar(
            select(CloudObject).where(
                CloudObject.club_id == self.ctx.club_id, CloudObject.storage_key == key
            )
        )

    def status_for(self, key: str) -> CloudObject | None:
        self.require_read()
        if not can_read_key(self.session, self.ctx, key):
            raise NotFound("file")
        return self.object_for(key)

    def _queue(self, key: str, area: str, *, user_id: str | None) -> CloudObject:
        obj = self.object_for(key)
        if obj is None:
            obj = CloudObject(club_id=self.ctx.club_id, storage_key=key, area=area)
            self.session.add(obj)
        elif obj.status in (ObjectStatus.UPLOADED, ObjectStatus.UPLOADING, ObjectStatus.QUEUED):
            return obj
        obj.status = ObjectStatus.QUEUED.value
        obj.attempts = 0
        obj.next_attempt_at = None
        obj.last_error = None
        obj.local_deleted = False
        obj.requested_by = user_id
        return obj

    def request_upload(self, key: str, storage: Any) -> CloudObject:
        """The "upload to the cloud" button: one file the caller may read."""
        self.require_read()
        if not can_read_key(self.session, self.ctx, key):
            raise NotFound("file")
        if not self.can_request_uploads():
            raise PermissionDenied(f"{RESOURCE}.update")
        area = key.split("/")[1]
        mode, _enc = area_config(self.settings_row(), area)
        if area not in BY_KEY or mode == AreaMode.OFF:
            raise ValidationFailed({"_": "cloud.error.area_off"})
        if connected_account(self.session, self.ctx.club_id) is None:
            raise ValidationFailed({"_": "cloud.error.not_connected"})
        if not storage.exists(key):
            raise NotFound("file")
        obj = self._queue(key, area, user_id=self.ctx.actor.user_id)
        self.session.flush()
        self._audit("cloud_upload_requested", summary=area)
        return obj

    def bulk_upload(self, area: str, settings: Settings) -> int:
        """Queue every existing local file of an area that has no cloud copy yet."""
        self.require_admin()
        if area not in {a.key for a in available_areas(self.session, self.ctx.club_id)}:
            raise NotFound("area")
        mode, _enc = area_config(self.settings_row(), area)
        if mode == AreaMode.OFF:
            raise ValidationFailed({"_": "cloud.error.area_off"})
        if connected_account(self.session, self.ctx.club_id) is None:
            raise ValidationFailed({"_": "cloud.error.not_connected"})
        folder = settings.uploads_dir / self.ctx.club_id / area
        n = 0
        for path in sorted(folder.glob("*")) if folder.is_dir() else []:
            if not path.is_file() or path.suffix == ".tmp":
                continue
            key = f"{self.ctx.club_id}/{area}/{path.name}"
            obj = self.object_for(key)
            if obj is not None and obj.status in (
                ObjectStatus.UPLOADED,
                ObjectStatus.QUEUED,
                ObjectStatus.UPLOADING,
            ):
                continue
            self._queue(key, area, user_id=self.ctx.actor.user_id)
            n += 1
        self.session.flush()
        self._audit("cloud_bulk_upload", summary=area, count=n)
        return n

    def retry_errors(self, storage: Storage, area: str | None = None) -> RetryResult:
        """Repeat what failed. The job may finish a row meanwhile, so only a row that is
        still an error is changed."""
        self.require_admin()
        mirror = self.settings_row().mirror_deletions
        stmt = select(CloudObject).where(
            CloudObject.club_id == self.ctx.club_id,
            CloudObject.status == ObjectStatus.ERROR.value,
        )
        if area:
            stmt = stmt.where(CloudObject.area == area)
        result = RetryResult()
        for obj in self.session.scalars(stmt).all():
            result.errors += 1
            outcome, values = self._repeat(obj, storage, mirror)
            if values:
                changed = self.session.execute(
                    update(CloudObject)
                    .where(
                        CloudObject.id == obj.id,
                        CloudObject.status == ObjectStatus.ERROR.value,
                    )
                    .values(attempts=0, next_attempt_at=None, last_error=None, **values)
                    .execution_options(synchronize_session=False)
                )
                self.session.expire(obj)
                if not cast("CursorResult[Any]", changed).rowcount:
                    continue
            setattr(result, outcome, getattr(result, outcome) + 1)
        n = result.repeated + result.kept + result.closed
        if n:
            self._audit("cloud_retry", summary=area or "all", count=n)
        return result

    @staticmethod
    def _repeat(obj: CloudObject, storage: Storage, mirror: bool) -> tuple[str, dict[str, Any]]:
        """What "repeat" makes of an error: a counter of :class:`RetryResult` and the new
        values of the row.

        A copy in the cloud is deleted only when all of it is known: the deletion failed,
        the file was deleted here on purpose and is not here, and the club still mirrors
        deletions. In any other case a copy that is there stays, and a file that is not
        here is never "uploaded". Rows of older versions follow the same rule."""
        queued = {"status": ObjectStatus.QUEUED.value}
        uploaded = {"status": ObjectStatus.UPLOADED.value}
        deleted = {"status": ObjectStatus.DELETED.value}
        no_copy = obj.remote_id is None or obj.last_error == REMOTE_MISSING
        if obj.area == BACKUPS:
            if obj.delete_failed:
                # The retention looks at the copy again: it deletes it, or keeps it when
                # the club wants more copies by now.
                return "repeated", uploaded
            if not no_copy and obj.last_error == LOCAL_MISSING:
                return "repeated", {}  # the job looks for the copy in the cloud
            name = obj.storage_key.rsplit("/", 1)[-1]
            if (storage_settings().backups_dir / name).is_file():
                return "repeated", {**queued, "remote_id": None}
            return "closed", deleted
        if storage.exists(obj.storage_key):
            if obj.delete_failed:  # the file came back: its copy is wanted again
                return "kept", {**uploaded, "local_deleted": False}
            return "repeated", queued
        if no_copy:
            if obj.local_deleted:
                return "closed", deleted
            if obj.remote_id is None:
                return "repeated", queued  # says again that the file is not on the disk
            return "lost", {}
        if obj.delete_failed and mirror:
            return "repeated", {"status": ObjectStatus.DELETE_PENDING.value}
        return "kept", uploaded

    def request_restore(self, object_id: str, storage: Any) -> CloudObject:
        self.require_admin()
        obj = self.session.get(CloudObject, object_id)
        if obj is None or obj.club_id != self.ctx.club_id or obj.area == BACKUPS:
            raise NotFound("cloud object")
        if obj.status != ObjectStatus.UPLOADED or not obj.remote_id:
            raise ValidationFailed({"_": "cloud.error.not_in_cloud"})
        if storage.exists(obj.storage_key):
            raise ValidationFailed({"_": "cloud.error.local_exists"})
        obj.restore_requested = True
        obj.last_error = None
        self._audit("cloud_restore_requested", summary=obj.area)
        return obj


def club_name(session: Session, club_id: str) -> str:
    club = session.get(Club, club_id)
    name = (club.name if club else "") or club_id
    return "".join(ch for ch in name if ch not in '/\\:*?"<>|').strip()[:100] or club_id


def spool_dir(settings: Settings) -> Path:
    return settings.data_dir / "cloud" / "spool"
