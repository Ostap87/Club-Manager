"""Admin "Backups" tab and JSON API: status, list, create now, authorized download."""

from __future__ import annotations

from datetime import datetime

from fastapi import APIRouter, HTTPException
from fastapi.responses import FileResponse, JSONResponse, Response
from pydantic import BaseModel
from sqlalchemy.orm import Session

from app.core import backup
from app.core.audit.service import record
from app.core.auth.deps import AdminActor, DbSession, SettingsDep
from app.core.config import Settings
from app.core.web.templating import PageDep, redirect

# Mounted under the admin routers: /admin/backups and /api/v1/admin/backups.
web = APIRouter(prefix="/backups", include_in_schema=False)
api = APIRouter(prefix="/backups", tags=["admin"])


class BackupOut(BaseModel):
    name: str
    size: int
    created_at: datetime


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
    return FileResponse(info.path, media_type="application/zip", filename=info.name)


# ---- web --------------------------------------------------------------------------------


@web.get("")
def backups_page(page: PageDep, settings: SettingsDep, actor: AdminActor) -> Response:
    health = backup.get_health(settings)
    return page.render(
        "core/admin/backups.html",
        health=health,
        backups=backup.list_backups(settings),
        retention=settings.backup_retention_count,
        tab="backups",
    )


@web.post("")
def backups_create(db: DbSession, settings: SettingsDep, actor: AdminActor) -> Response:
    try:
        info = backup.create_backup(settings)
    except backup.BackupLocked:
        return redirect("/admin/backups", flash=("error", "backup.flash.locked"))
    except backup.BackupError:
        return redirect("/admin/backups", flash=("error", "backup.flash.failed"))
    _audit(db, "created", info.name)
    return redirect("/admin/backups", flash=("success", "backup.flash.created"))


@web.get("/{name}/download")
def backups_download(
    name: str, db: DbSession, settings: SettingsDep, actor: AdminActor
) -> Response:
    return _download(db, settings, name)


# ---- API --------------------------------------------------------------------------------


@api.get("", response_model=BackupListOut)
def api_backups(settings: SettingsDep, actor: AdminActor) -> BackupListOut:
    return BackupListOut(
        status=_status_out(settings),
        backups=[
            BackupOut(name=b.name, size=b.size, created_at=b.created_at)
            for b in backup.list_backups(settings)
        ],
    )


@api.post("", response_model=BackupOut, status_code=201)
def api_backup_create(db: DbSession, settings: SettingsDep, actor: AdminActor) -> Response:
    try:
        info = backup.create_backup(settings)
    except backup.BackupLocked:
        return JSONResponse({"detail": "backup_in_progress"}, status_code=409)
    except backup.UnsupportedDatabase:
        return JSONResponse({"detail": "backup_unsupported_database"}, status_code=501)
    except backup.BackupError:
        return JSONResponse({"detail": "backup_failed"}, status_code=500)
    _audit(db, "created", info.name)
    out = BackupOut(name=info.name, size=info.size, created_at=info.created_at)
    return JSONResponse(out.model_dump(mode="json"), status_code=201)


@api.get("/{name}/download")
def api_backup_download(
    name: str, db: DbSession, settings: SettingsDep, actor: AdminActor
) -> Response:
    return _download(db, settings, name)
