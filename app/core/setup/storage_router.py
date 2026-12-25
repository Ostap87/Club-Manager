"""Where the data is stored: the last step of the first-run wizard and, later, the page
behind Settings -> Сховище. Only the installation's owner (super-admin) decides: the
answer is a folder on the server's file system."""

from __future__ import annotations

from datetime import datetime
from pathlib import Path
from typing import Annotated, Any

from fastapi import Form, HTTPException
from fastapi.responses import Response
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy.orm import Session

from app.core.admin.backups import SuperAdminActor
from app.core.audit.service import record
from app.core.auth.confirm import Confirmed
from app.core.auth.deps import DbSession, SettingsDep
from app.core.backup import mirror
from app.core.backup.service import list_backups
from app.core.config import Settings
from app.core.errors import ValidationFailed
from app.core.models import Club
from app.core.modules.registry import ModuleAccess, registry
from app.core.storage.space import QUOTA_EXTENSION_POINT, disk_usage, format_size
from app.core.web.release import APIRouter
from app.core.web.templating import PageDep, redirect

web = APIRouter(include_in_schema=False)
api = APIRouter(prefix="/api/v1/admin/storage-location", tags=["admin"])

PAGE = "/setup/storage"
CLOUD_MODULE = "cloud"
CLOUD_PAGE = "/admin/cloud"


def _club(db: Session) -> Club:
    club = mirror.primary_club(db)
    if club is None:
        raise HTTPException(404)
    return club


def _cloud(db: Session, club: Club) -> dict[str, Any] | None:
    """The cloud copy, when the module is on: whether an account is connected."""
    if registry.get(CLOUD_MODULE) is None or not ModuleAccess(db, club.id).is_enabled(CLOUD_MODULE):
        return None
    connected = False
    for module, quota in registry.extensions(QUOTA_EXTENSION_POINT):
        if module == CLOUD_MODULE:
            try:
                connected = quota(db, club.id) is not None
            except Exception:  # a broken provider must not break the page
                connected = False
    return {"href": CLOUD_PAGE, "connected": connected}


def _state(db: Session, settings: Settings, club: Club) -> dict[str, Any]:
    chosen = mirror.choice(club)
    data_dir = settings.data_dir.resolve()
    target = Path(chosen.folder) if chosen.folder else None
    copies = mirror.mirrored(club)
    return {
        "choice": chosen,
        "data_dir": data_dir,
        "usage": disk_usage(settings),
        "folder_name": mirror.folder_name(club.name),
        "target": target,
        "same_disk": mirror.same_disk(data_dir, target) if target is not None else None,
        "copies": copies,
        "local_backups": len(list_backups(settings)),
        "cloud": _cloud(db, club),
    }


def _page(
    page: Any,
    db: Session,
    settings: Settings,
    club: Club,
    *,
    errors: dict[str, str] | None = None,
    typed: str | None = None,
) -> Response:
    return page.render(  # type: ignore[no-any-return]
        "core/setup/storage.html",
        status_code=400 if errors else 200,
        s=_state(db, settings, club),
        size=lambda n: format_size(n, page.t.gettext),
        errors=errors or {},
        typed=typed,
    )


@web.get(PAGE)
def storage_step(
    page: PageDep, db: DbSession, settings: SettingsDep, actor: SuperAdminActor
) -> Response:
    return _page(page, db, settings, _club(db))


def _save(db: Session, settings: Settings, club: Club, raw: str) -> Path | None:
    before = mirror.choice(club).folder
    target = mirror.save_choice(settings, club, raw)
    after = mirror.choice(club).folder
    if before != after:
        # Without the path: the audit log is read by every administrator of the club,
        # and where the copies are is the owner's business.
        state = "off" if after is None else ("on" if before is None else "moved")
        record(
            db,
            "storage_location",
            "club",
            club.id,
            summary=f"Second copy of backups: {state}",
            club_id=club.id,
        )
    db.commit()
    return target


@web.post(PAGE)
def storage_step_save(
    page: PageDep,
    db: DbSession,
    settings: SettingsDep,
    actor: SuperAdminActor,
    _confirmed: Confirmed,
    action: Annotated[str, Form(max_length=16)] = "save",
    mirror_dir: Annotated[str, Form(max_length=600)] = "",
) -> Response:
    club = _club(db)
    if action == "skip":
        mirror.skip(club)
        db.commit()
        return redirect("/")
    if action == "copy":
        if mirror.choice(club).folder is None:
            return redirect(PAGE, flash=("error", "setup.storage.copy_failed"))
        mirror.copy_all(settings)
        return redirect(PAGE, flash=("info", "setup.storage.copying"))
    try:
        target = _save(db, settings, club, mirror_dir)
    except ValidationFailed as e:
        db.rollback()
        return _page(page, db, settings, club, errors=e.errors, typed=mirror_dir)
    if target is None:
        return redirect(PAGE, flash=("success", "setup.storage.saved_off"))
    mirror.copy_all(settings)  # what there already is goes there, in the background
    return redirect(PAGE, flash=("success", "setup.storage.saved"))


# ---- API ------------------------------------------------------------------------------------


class StorageLocationIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    mirror_dir: str = Field(
        default="",
        max_length=600,
        description="An existing folder on the server; empty switches the second copy off",
    )


class StorageLocationOut(BaseModel):
    """Where the data is. ``mirror_dir`` is the place the owner chose; the application
    writes into ``folder`` inside it. Copies are made in the background: ``copies``,
    ``last_copy_at`` and ``last_error`` describe what is there right now."""

    data_dir: str
    free_bytes: int | None
    answered: bool
    mirror_dir: str | None
    folder: str | None
    same_disk: bool | None
    copies: int
    last_copy_at: datetime | None
    last_error: str | None
    cloud_connected: bool | None = Field(description="null: the cloud module is off")


def _out(db: Session, settings: Settings, club: Club) -> StorageLocationOut:
    s = _state(db, settings, club)
    chosen: mirror.StorageChoice = s["choice"]
    return StorageLocationOut(
        data_dir=str(s["data_dir"]),
        free_bytes=s["usage"].free if s["usage"] else None,
        answered=chosen.answered,
        mirror_dir=chosen.mirror_dir,
        folder=str(s["target"]) if s["target"] else None,
        same_disk=s["same_disk"],
        copies=len(s["copies"]),
        last_copy_at=chosen.last_ok,
        last_error=chosen.last_error,
        cloud_connected=s["cloud"]["connected"] if s["cloud"] else None,
    )


@api.get("", response_model=StorageLocationOut)
def api_storage_location(
    db: DbSession, settings: SettingsDep, actor: SuperAdminActor
) -> StorageLocationOut:
    return _out(db, settings, _club(db))


@api.put("", response_model=StorageLocationOut, responses={422: {}})
def api_storage_location_save(
    body: StorageLocationIn,
    db: DbSession,
    settings: SettingsDep,
    actor: SuperAdminActor,
    _confirmed: Confirmed,
) -> StorageLocationOut:
    """Choose the folder for the second copy of backups. The application creates
    ``<club> — Sport Club Manager`` in it and starts copying the existing backups."""
    club = _club(db)
    try:
        target = _save(db, settings, club, body.mirror_dir)
    except ValidationFailed as e:
        db.rollback()
        raise HTTPException(422, detail={"errors": e.errors}) from e
    if target is not None:
        mirror.copy_all(settings)
    return _out(db, settings, club)


@api.post("/copy", response_model=StorageLocationOut, responses={409: {}})
def api_storage_location_copy(
    db: DbSession,
    settings: SettingsDep,
    actor: SuperAdminActor,
    _confirmed: Confirmed,
) -> StorageLocationOut:
    """Start copying the backups that are not in the second place yet. 409: no place
    is chosen."""
    club = _club(db)
    if mirror.choice(club).folder is None:
        raise HTTPException(409, detail={"error": "no_place"})
    mirror.copy_all(settings)
    return _out(db, settings, club)
