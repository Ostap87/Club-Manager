"""Admin "Backups" tab and JSON API: status, list, create now, authorized download.

A backup holds the whole instance (every club, all personal documents), so access is
limited to the super-admin; club admins and coaches get 403.
"""

from __future__ import annotations

from datetime import datetime
from typing import Annotated

from fastapi import Depends, HTTPException
from fastapi.responses import FileResponse, JSONResponse, Response
from pydantic import BaseModel
from sqlalchemy.orm import Session

from app.core import backup
from app.core.audit.service import record
from app.core.auth.confirm import Confirmed
from app.core.auth.deps import AdminActor, DbSession, SettingsDep
from app.core.backup import keys, mirror
from app.core.config import Settings
from app.core.context import Actor
from app.core.rbac.service import PermissionDenied
from app.core.web.release import APIRouter
from app.core.web.templating import PageDep, redirect

# Mounted under the admin routers: /admin/backups and /api/v1/admin/backups.
web = APIRouter(prefix="/backups", include_in_schema=False)
api = APIRouter(prefix="/backups", tags=["admin"])


def require_superadmin(actor: AdminActor) -> Actor:
    if not actor.is_superadmin:
        raise PermissionDenied("backup")
    return actor


SuperAdminActor = Annotated[Actor, Depends(require_superadmin)]


class BackupOut(BaseModel):
    name: str
    size: int
    created_at: datetime
    encrypted: bool = False
    key_number: str | None = None  # of the recovery key an encrypted one needs
    damaged: bool = False  # named as encrypted, but no key opens it


class BackupStatusOut(BaseModel):
    level: str  # ok | warn | error | never
    last_attempt_at: datetime | None = None
    last_success_at: datetime | None = None
    ok: bool | None = None
    file: str | None = None
    size: int | None = None
    duration_seconds: float | None = None
    error: str | None = None


class BackupListOut(BaseModel):
    status: BackupStatusOut
    backups: list[BackupOut]


def _backup_out(info: backup.BackupInfo) -> BackupOut:
    return BackupOut(
        name=info.name,
        size=info.size,
        created_at=info.created_at,
        encrypted=info.encrypted,
        key_number=backup.needed_key(info.path) if info.encrypted else None,
        damaged=backup.is_damaged(info.path),
    )


def _audit(db: Session, event: str, name: str) -> None:
    record(db, "backup", "backup", name, summary=event)
    db.commit()


def _status_out(settings: Settings) -> BackupStatusOut:
    health = backup.get_health(settings)
    s = health.status or {}
    return BackupStatusOut(
        level=health.level,
        last_attempt_at=s.get("last_attempt_at"),
        last_success_at=health.last_success_at,
        ok=s.get("ok"),
        file=s.get("file"),
        size=s.get("size"),
        duration_seconds=s.get("duration_seconds"),
        error=s.get("error"),
    )


def _download(db: Session, settings: Settings, name: str) -> Response:
    # The name is matched against a strict pattern and the actual directory listing,
    # so "..", slashes or any other file under data/ can never be served.
    info = backup.get_backup(settings, name)
    if info is None:
        raise HTTPException(404)
    _audit(db, "downloaded", info.name)
    media_type = "application/octet-stream" if info.encrypted else "application/zip"
    return FileResponse(info.path, media_type=media_type, filename=info.name)


# ---- web --------------------------------------------------------------------------------


@web.get("")
def backups_page(
    page: PageDep, db: DbSession, settings: SettingsDep, actor: SuperAdminActor
) -> Response:
    health = backup.get_health(settings)
    return page.render(
        "core/admin/backups.html",
        health=health,
        backups=(listed := backup.list_backups(settings)),
        damaged={b.name for b in listed if backup.is_damaged(b.path)},
        retention=settings.backup_retention_count,
        encryption=keys.state(keys.load(settings), mirror.primary_club(db)),
        tab="backups",
    )


@web.post("")
def backups_create(db: DbSession, settings: SettingsDep, actor: SuperAdminActor) -> Response:
    try:
        info = backup.create_backup(settings)
    except backup.BackupLocked:
        return redirect("/admin/backups", flash=("error", "backup.flash.locked"))
    except backup.DatabaseDamaged:  # the page says what to do
        return redirect("/admin/backups", flash=("error", "backup.flash.damaged"))
    except backup.BackupError:
        return redirect("/admin/backups", flash=("error", "backup.flash.failed"))
    _audit(db, "created", info.name)
    return redirect("/admin/backups", flash=("success", "backup.flash.created"))


@web.get("/{name}/download")
def backups_download(
    name: str, db: DbSession, settings: SettingsDep, actor: SuperAdminActor, _confirmed: Confirmed
) -> Response:
    return _download(db, settings, name)


# ---- API --------------------------------------------------------------------------------


@api.get("", response_model=BackupListOut)
def api_backups(settings: SettingsDep, actor: SuperAdminActor) -> BackupListOut:
    return BackupListOut(
        status=_status_out(settings),
        backups=[_backup_out(b) for b in backup.list_backups(settings)],
    )


@api.post("", response_model=BackupOut, status_code=201)
def api_backup_create(db: DbSession, settings: SettingsDep, actor: SuperAdminActor) -> Response:
    try:
        info = backup.create_backup(settings)
    except backup.BackupLocked:
        return JSONResponse({"detail": "backup_in_progress"}, status_code=409)
    except backup.UnsupportedDatabase:
        return JSONResponse({"detail": "backup_unsupported_database"}, status_code=501)
    except backup.BackupError:
        return JSONResponse({"detail": "backup_failed"}, status_code=500)
    _audit(db, "created", info.name)
    return JSONResponse(_backup_out(info).model_dump(mode="json"), status_code=201)


@api.get("/{name}/download")
def api_backup_download(
    name: str, db: DbSession, settings: SettingsDep, actor: SuperAdminActor, _confirmed: Confirmed
) -> Response:
    return _download(db, settings, name)
