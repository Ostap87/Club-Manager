"""Admin tab "Хмара", file badges and the ``/api/v1/cloud`` API. No network I/O here."""

from __future__ import annotations

from datetime import datetime
from typing import Annotated, Any

from fastapi import Form, Request
from fastapi.responses import Response
from jinja2 import pass_context
from markupsafe import Markup
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.admin.backup_encryption import ANSWER_MAX, PRIVATE, ConfirmIn, RecoveryKeyOut
from app.core.admin.backups import SuperAdminActor
from app.core.auth.confirm import Confirmed
from app.core.auth.deps import AdminActor, ClubCtx, DbSession, SettingsDep, csrf_token_for
from app.core.backup import keys
from app.core.backup.keys import BackupKey
from app.core.config import Settings
from app.core.context import Actor, ClubContext
from app.core.db import get_db
from app.core.errors import ValidationFailed
from app.core.modules.registry import ModuleAccess
from app.core.rbac.service import PermissionService
from app.core.storage import StorageDep
from app.core.storage.space import format_size
from app.core.web.release import APIRouter
from app.core.web.templating import PageDep, redirect
from app.modules.cloud import keeping
from app.modules.cloud.models import UNCONFIRMED, AccountStatus, CloudObject
from app.modules.cloud.service import (
    MODULE,
    RESOURCE,
    CloudService,
    area_config,
    cloud_env,
    connected_account,
    find_settings_row,
    quota_info,
    standing_retention,
)
from app.modules.cloud.sync import revoke_in_background, start_connect_worker

web = APIRouter(include_in_schema=False)
api = APIRouter(tags=["cloud"])


def widget_context(db: Session, ctx: ClubContext) -> dict[str, Any]:
    account = CloudService(db, ctx).account()
    if account is None:
        return {}
    problem = db.scalar(
        select(CloudObject.id)
        .where(
            CloudObject.club_id == ctx.club_id,
            CloudObject.last_error.is_not(None),
            CloudObject.last_error.not_like(f"{UNCONFIRMED}%"),
        )
        .limit(1)
    ) or standing_retention(db, ctx.club_id)
    return {
        "state": AccountStatus(account.status).value,
        "last_sync_at": account.last_sync_at,
        "warning": bool(problem or account.last_error or account.status == AccountStatus.REAUTH),
    }


def _back(level: str, key: str) -> Response:
    return redirect("/admin/cloud", flash=(level, key))


def _first_error(exc: ValidationFailed) -> str:
    return next(iter(exc.errors.values()))


# ---- admin tab -----------------------------------------------------------------------------


def _page_context(svc: CloudService, storage: Any, settings: Settings) -> dict[str, Any]:
    env = cloud_env()
    acc = svc.account()
    row = svc.settings_row()
    return {
        "tab": "cloud",
        "env_ok": env.google_configured,
        "acc": acc,
        "row": row,
        "areas": svc.area_rows(),
        "backup_counts": svc.backup_counts(),
        "errors_list": svc.recent_errors(),
        "standing": standing_retention(svc.session, svc.ctx.club_id) if acc else None,
        "missing": svc.missing_locally(storage) if acc else [],
        "quota": quota_info(svc.session, svc.ctx.club_id),
        "is_superadmin": svc.ctx.actor.is_superadmin,
        "key": keeping.look(svc.session, settings) if svc.ctx.actor.is_superadmin else None,
    }


@web.get("/admin/cloud")
def cloud_admin(
    page: PageDep,
    db: DbSession,
    ctx: ClubCtx,
    settings: SettingsDep,
    storage: StorageDep,
    actor: AdminActor,
) -> Response:
    svc = CloudService(db, ctx)
    data = _page_context(svc, storage, settings)
    db.commit()
    return page.render("cloud/admin.html", size=lambda n: format_size(n, page.t.gettext), **data)


@web.get("/admin/cloud/connect-status")
def connect_status(page: PageDep, db: DbSession, ctx: ClubCtx, actor: AdminActor) -> Response:
    acc = CloudService(db, ctx).account()
    if acc is None or acc.status != AccountStatus.CONNECTING:
        return Response(status_code=204, headers={"HX-Refresh": "true"})
    return page.render("cloud/_connecting.html", acc=acc)


@web.post("/admin/cloud/connect")
def connect(
    db: DbSession,
    ctx: ClubCtx,
    settings: SettingsDep,
    actor: AdminActor,
    _confirmed: Confirmed,
) -> Response:
    try:
        CloudService(db, ctx).start_connect(cloud_env())
    except ValidationFailed as e:
        db.rollback()
        return _back("error", _first_error(e))
    db.commit()
    start_connect_worker(ctx.club_id, settings)
    return _back("info", "cloud.flash.connecting")


@web.post("/admin/cloud/connect/cancel")
def connect_cancel(db: DbSession, ctx: ClubCtx, actor: AdminActor) -> Response:
    CloudService(db, ctx).cancel_connect()
    db.commit()
    return _back("info", "cloud.flash.cancelled")


@web.post("/admin/cloud/disconnect")
def disconnect(
    db: DbSession,
    ctx: ClubCtx,
    actor: AdminActor,
    _confirmed: Confirmed,
) -> Response:
    tokens = CloudService(db, ctx).disconnect()
    db.commit()
    revoke_in_background(tokens)
    return _back("success", "cloud.flash.disconnected")


@web.post("/admin/cloud/settings")
async def save_settings(
    request: Request,
    db: DbSession,
    ctx: ClubCtx,
    actor: AdminActor,
    _confirmed: Confirmed,
) -> Response:
    form = await request.form()
    svc = CloudService(db, ctx)
    raw: dict[str, Any] = {"areas": {}, "mirror_deletions": form.get("mirror_deletions") == "on"}
    for a in svc.area_rows():
        raw["areas"][a.key] = {
            "mode": str(form.get(f"mode_{a.key}", a.mode)),
            "encrypt": form.get(f"encrypt_{a.key}") == "on",
            "confirm_plain": form.get(f"confirm_plain_{a.key}") == "on",
        }
    if actor.is_superadmin and form.get("backups_mode") is not None:
        raw["backups_mode"] = str(form.get("backups_mode"))
        raw["backups_keep"] = str(form.get("backups_keep") or "7")
    try:
        svc.save_settings(raw)
    except ValidationFailed as e:
        db.rollback()
        return _back("error", _first_error(e))
    db.commit()
    return _back("success", "cloud.flash.saved")


@web.post("/admin/cloud/areas/{area}/upload-all")
def upload_all(
    area: str,
    db: DbSession,
    ctx: ClubCtx,
    settings: SettingsDep,
    actor: AdminActor,
    _confirmed: Confirmed,
) -> Response:
    try:
        CloudService(db, ctx).bulk_upload(area, settings)
    except ValidationFailed as e:
        db.rollback()
        return _back("error", _first_error(e))
    db.commit()
    return _back("success", "cloud.flash.bulk_queued")


@web.post("/admin/cloud/retry")
def retry(
    db: DbSession, ctx: ClubCtx, storage: StorageDep, actor: AdminActor, area: str | None = None
) -> Response:
    result = CloudService(db, ctx).retry_errors(storage, area)
    db.commit()
    return _back(*result.message)


@web.post("/admin/cloud/objects/{object_id}/restore")
def restore(
    object_id: str, db: DbSession, ctx: ClubCtx, storage: StorageDep, actor: AdminActor
) -> Response:
    try:
        CloudService(db, ctx).request_restore(object_id, storage)
    except ValidationFailed as e:
        db.rollback()
        return _back("error", _first_error(e))
    db.commit()
    return _back("success", "cloud.flash.restore_queued")


# ---- the key of the encrypted copies ----------------------------------------------------------


def _key_page(
    page: Any,
    db: Session,
    settings: Settings,
    *,
    shown: BackupKey | None = None,
    errors: dict[str, str] | None = None,
) -> Response:
    response: Response = page.render(
        "cloud/key.html",
        status_code=422 if errors else 200,
        k=keeping.look(db, settings),
        shown=keys.recovery_text(shown) if shown else None,
        shown_number=shown.number if shown else None,
        errors=errors or {},
        tab="cloud",
    )
    response.headers.update(PRIVATE)
    return response


@web.get("/admin/cloud/key")
def key_page(
    page: PageDep, db: DbSession, ctx: ClubCtx, settings: SettingsDep, actor: SuperAdminActor
) -> Response:
    return _key_page(page, db, settings)


@web.post("/admin/cloud/key/show")
def key_show(
    page: PageDep,
    db: DbSession,
    ctx: ClubCtx,
    settings: SettingsDep,
    actor: SuperAdminActor,
    _confirmed: Confirmed,
) -> Response:
    """The key, in the answer to this POST only."""
    try:
        key = keeping.show(db, ctx.club_id, settings)
    except ValidationFailed as e:
        return _key_page(page, db, settings, errors=e.errors)
    return _key_page(page, db, settings, shown=key)


@web.post("/admin/cloud/key/confirm")
def key_confirm(
    page: PageDep,
    db: DbSession,
    ctx: ClubCtx,
    settings: SettingsDep,
    actor: SuperAdminActor,
    _confirmed: Confirmed,
    answer: Annotated[str, Form(alias="cloud_key_secret", max_length=ANSWER_MAX)] = "",
) -> Response:
    try:
        keeping.confirm(db, ctx.club_id, settings, answer)
    except ValidationFailed as e:
        return _key_page(page, db, settings, errors=e.errors)
    return redirect(keeping.PAGE, flash=("success", "cloud.key.flash.saved"))


# ---- file badge (HTMX) ------------------------------------------------------------------------


@web.post("/cloud/upload")
async def upload_button(
    request: Request, page: PageDep, db: DbSession, ctx: ClubCtx, storage: StorageDep
) -> Response:
    form = await request.form()
    key = str(form.get("key", ""))
    svc = CloudService(db, ctx)
    try:
        svc.request_upload(key, storage)
    except ValidationFailed as e:
        db.rollback()
        return page.toast(Response(status_code=204), _first_error(e), "error")
    db.commit()
    html = badge_html(
        db, ctx, key, page.t.gettext, csrf_token_for(request, page.auth, page.settings)
    )
    return page.toast(Response(html, media_type="text/html"), "cloud.flash.queued")


def badge_html(session: Session, ctx: ClubContext, key: str, gettext: Any, csrf: str) -> str:
    """The status badge of one stored file for the current user ('' when not applicable)."""
    if not ModuleAccess(session, ctx.club_id).is_enabled(MODULE, ctx.actor.role):
        return ""
    perms = PermissionService(session, ctx.actor)
    if not ctx.actor.is_admin and not perms.can_read(RESOURCE):
        return ""
    parts = key.split("/")
    if len(parts) < 3 or parts[0] != ctx.club_id:
        return ""
    area = parts[1]
    mode, encrypt = area_config(find_settings_row(session, ctx.club_id), area)
    obj = session.query(CloudObject).filter_by(club_id=ctx.club_id, storage_key=key).one_or_none()
    connected = connected_account(session, ctx.club_id) is not None
    if obj is None and (mode == "off" or not connected):
        return ""
    can_upload = (
        connected
        and mode != "off"
        and (ctx.actor.is_admin or perms.can(f"{RESOURCE}.update"))
        and (obj is None or obj.status in ("error", "deleted"))
    )
    from app.core.web.templating import templates

    tpl = templates().env.get_template("cloud/_badge.html")
    return str(
        tpl.render(
            _=gettext,
            key=key,
            obj=obj,
            mode=mode,
            encrypt=encrypt,
            connected=connected,
            can_upload=can_upload,
            csrf_token=csrf,
        )
    )


@pass_context
def file_badge(context: Any, key: str) -> Markup:
    """Template global behind ``core/partials/_file_cloud.html`` (extension point
    ``file.badge``)."""
    actor: Actor | None = context.get("actor")
    if actor is None or actor.club_id is None or not key:
        return Markup("")
    session = get_db().session()
    try:
        ctx = ClubContext(club_id=actor.club_id, actor=actor)
        html = badge_html(session, ctx, key, context["_"], context.get("csrf_token", ""))
    except Exception:
        return Markup("")
    finally:
        session.close()
    return Markup(html)  # noqa: S704 - rendered by the autoescaping environment


def install_template_globals() -> None:
    from app.core.web.templating import templates

    templates().env.globals["file_badge"] = file_badge


# ---- API -------------------------------------------------------------------------------


class AreaOut(BaseModel):
    area: str
    sensitive: bool
    mode: str
    encrypt: bool
    uploaded: int
    queued: int
    errors: int


class StatusOut(BaseModel):
    configured: bool
    provider: str | None
    status: str  # not_connected | connecting | connected | reauth | error
    account_email: str | None = None
    user_code: str | None = None
    verification_url: str | None = None
    quota_used: int | None = None
    quota_total: int | None = None
    last_sync_at: datetime | None = None
    last_error: str | None = None
    areas: list[AreaOut] = Field(default_factory=list)


@api.get("/cloud/status", response_model=StatusOut)
def api_status(db: DbSession, ctx: ClubCtx) -> Any:
    svc = CloudService(db, ctx)
    svc.require_read()
    acc = svc.account()
    out = StatusOut(
        configured=cloud_env().google_configured,
        provider=acc.provider if acc else None,
        status=acc.status if acc else "not_connected",
        last_sync_at=acc.last_sync_at if acc else None,
    )
    if acc is not None and svc.is_admin:
        out.account_email = acc.account_email
        out.user_code = acc.user_code
        out.verification_url = acc.verification_url
        out.quota_used, out.quota_total = acc.quota_used, acc.quota_total
        out.last_error = acc.last_error
    if svc.is_admin:
        out.areas = [
            AreaOut(area=a.key, **{k: v for k, v in vars(a).items() if k != "key"})
            for a in svc.area_rows()
        ]
    db.commit()
    return out


class AreaSettingIn(BaseModel):
    mode: str
    encrypt: bool
    confirm_plain: bool = False


class SettingsIn(BaseModel):
    areas: dict[str, AreaSettingIn] = Field(default_factory=dict)
    mirror_deletions: bool | None = None
    backups_mode: str | None = None
    backups_keep: int | None = None


class SettingsOut(BaseModel):
    areas: dict[str, dict[str, Any]]
    mirror_deletions: bool
    backups_mode: str
    backups_keep: int


def _settings_out(svc: CloudService) -> SettingsOut:
    row = svc.settings_row()
    return SettingsOut(
        areas={
            a.key: {"mode": a.mode, "encrypt": a.encrypt, "sensitive": a.sensitive}
            for a in svc.area_rows()
        },
        mirror_deletions=row.mirror_deletions,
        backups_mode=row.backups_mode,
        backups_keep=row.backups_keep,
    )


@api.get("/cloud/settings", response_model=SettingsOut)
def api_get_settings(db: DbSession, ctx: ClubCtx, actor: AdminActor) -> Any:
    out = _settings_out(CloudService(db, ctx))
    db.commit()
    return out


@api.put("/cloud/settings", response_model=SettingsOut)
def api_put_settings(
    body: SettingsIn,
    db: DbSession,
    ctx: ClubCtx,
    actor: AdminActor,
    _confirmed: Confirmed,
) -> Any:
    svc = CloudService(db, ctx)
    raw = body.model_dump(exclude_none=True)
    raw["areas"] = {k: v.model_dump() for k, v in body.areas.items()}
    svc.save_settings(raw)
    db.commit()
    return _settings_out(svc)


class ObjectOut(BaseModel):
    key: str
    area: str
    status: str  # none | queued | uploading | uploaded | error | delete_pending | deleted
    encrypted: bool = False
    size: int | None = None
    uploaded_at: datetime | None = None
    last_error: str | None = None


def _object_out(key: str, obj: CloudObject | None) -> ObjectOut:
    if obj is None:
        return ObjectOut(
            key=key, area=key.split("/")[1] if key.count("/") >= 2 else "", status="none"
        )
    return ObjectOut(
        key=key,
        area=obj.area,
        status=obj.status,
        encrypted=obj.encrypted,
        size=obj.size,
        uploaded_at=obj.uploaded_at,
        last_error=obj.last_error,
    )


@api.get("/cloud/objects", response_model=ObjectOut)
def api_object(key: str, db: DbSession, ctx: ClubCtx) -> Any:
    return _object_out(key, CloudService(db, ctx).status_for(key))


class UploadIn(BaseModel):
    key: str = Field(max_length=255)


@api.post("/cloud/uploads", response_model=ObjectOut, status_code=202)
def api_upload(body: UploadIn, db: DbSession, ctx: ClubCtx, storage: StorageDep) -> Any:
    obj = CloudService(db, ctx).request_upload(body.key, storage)
    db.commit()
    return _object_out(body.key, obj)


@api.post("/cloud/connect", response_model=StatusOut, status_code=202)
def api_connect(
    db: DbSession,
    ctx: ClubCtx,
    settings: SettingsDep,
    actor: AdminActor,
    _confirmed: Confirmed,
) -> Any:
    acc = CloudService(db, ctx).start_connect(cloud_env())
    db.commit()
    start_connect_worker(ctx.club_id, settings)
    return StatusOut(configured=True, provider=acc.provider, status=acc.status)


@api.post("/cloud/disconnect", status_code=204)
def api_disconnect(
    db: DbSession,
    ctx: ClubCtx,
    actor: AdminActor,
    _confirmed: Confirmed,
) -> Response:
    tokens = CloudService(db, ctx).disconnect()
    db.commit()
    revoke_in_background(tokens)
    return Response(status_code=204)


class CountOut(BaseModel):
    queued: int


@api.post("/cloud/areas/{area}/upload-all", response_model=CountOut, status_code=202)
def api_upload_all(
    area: str,
    db: DbSession,
    ctx: ClubCtx,
    settings: SettingsDep,
    actor: AdminActor,
    _confirmed: Confirmed,
) -> Any:
    n = CloudService(db, ctx).bulk_upload(area, settings)
    db.commit()
    return CountOut(queued=n)


@api.post("/cloud/retry", response_model=CountOut, status_code=202)
def api_retry(
    db: DbSession, ctx: ClubCtx, storage: StorageDep, actor: AdminActor, area: str | None = None
) -> Any:
    n = CloudService(db, ctx).retry_errors(storage, area).repeated
    db.commit()
    return CountOut(queued=n)


@api.post("/cloud/objects/{object_id}/restore", response_model=ObjectOut, status_code=202)
def api_restore(
    object_id: str, db: DbSession, ctx: ClubCtx, storage: StorageDep, actor: AdminActor
) -> Any:
    obj = CloudService(db, ctx).request_restore(object_id, storage)
    db.commit()
    return _object_out(obj.storage_key, obj)


class CloudKeyOut(BaseModel):
    """The key of the encrypted copies, without the key itself."""

    key_number: str | None = Field(description="null: SCM_CLOUD_ENCRYPTION_KEY is not a key")
    saved: bool = Field(description="the present key was confirmed as saved")
    saved_key_number: str | None = Field(description="the key that was confirmed last")
    needed_for: str | None = Field(
        description="what opens with it alone: `backups`, `copies`, or null"
    )
    copies: int = Field(description="encrypted copies in the cloud a key like this opens")


def _cloud_key_out(db: Session, settings: Settings) -> CloudKeyOut:
    k = keeping.look(db, settings)
    return CloudKeyOut(
        key_number=k.key.number if k.key else None,
        saved=k.saved,
        saved_key_number=k.saved_number,
        needed_for=k.need,
        copies=k.copies,
    )


@api.get("/cloud/key", response_model=CloudKeyOut)
def api_key(db: DbSession, ctx: ClubCtx, settings: SettingsDep, actor: SuperAdminActor) -> Any:
    return _cloud_key_out(db, settings)


@api.post("/cloud/key/show", response_model=RecoveryKeyOut)
def api_key_show(
    response: Response,
    db: DbSession,
    ctx: ClubCtx,
    settings: SettingsDep,
    actor: SuperAdminActor,
    _confirmed: Confirmed,
) -> Any:
    """The key, to be saved outside the server."""
    key = keeping.show(db, ctx.club_id, settings)
    response.headers.update(PRIVATE)
    return RecoveryKeyOut(key_number=key.number, recovery_key=keys.recovery_text(key))


@api.post("/cloud/key/confirm", response_model=CloudKeyOut)
def api_key_confirm(
    body: ConfirmIn,
    db: DbSession,
    ctx: ClubCtx,
    settings: SettingsDep,
    actor: SuperAdminActor,
    _confirmed: Confirmed,
) -> Any:
    """Prove that the key was saved: send it, or its last group, back."""
    keeping.confirm(db, ctx.club_id, settings, body.answer)
    return _cloud_key_out(db, settings)
