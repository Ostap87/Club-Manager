"""Admin tab "Сховище", API, dashboard widget, admin banner (a Jinja global)."""

from __future__ import annotations

from typing import Any

from fastapi.responses import Response
from jinja2 import pass_context
from markupsafe import Markup
from pydantic import BaseModel
from sqlalchemy.orm import Session

from app.core.auth.deps import AdminActor, ClubCtx, DbSession, SettingsDep
from app.core.context import Actor, ClubContext
from app.core.db import get_db
from app.core.storage import storage_settings
from app.core.storage.space import format_size, space_status
from app.core.web.release import APIRouter
from app.core.web.templating import PageDep
from app.modules.storage_monitor.service import banner_state, overview

web = APIRouter(include_in_schema=False)
api = APIRouter(tags=["storage"])


@web.get("/admin/storage")
def storage_page(
    page: PageDep, db: DbSession, ctx: ClubCtx, settings: SettingsDep, actor: AdminActor
) -> Response:
    data = overview(db, settings, ctx.club_id)
    return page.render(
        "storage_monitor/admin.html",
        tab="storage",
        o=data,
        size=lambda n: format_size(n, page.t.gettext),
        show_backups=actor.is_superadmin,
    )


class DiskOut(BaseModel):
    level: str
    total: int
    used: int
    free: int
    free_percent: float


class AreaOut(BaseModel):
    area: str
    bytes: int
    files: int


class QuotaOut(BaseModel):
    provider: str
    used: int
    total: int | None
    low: bool


class StorageOut(BaseModel):
    disk: DiskOut
    database: int
    uploads: int
    uploads_files: int
    backups: int
    other: int
    areas: list[AreaOut]
    cloud: list[QuotaOut]
    warn_percent: float
    min_free_mb: int


@api.get("/storage", response_model=StorageOut)
def storage_api(db: DbSession, ctx: ClubCtx, settings: SettingsDep, actor: AdminActor) -> Any:
    o = overview(db, settings, ctx.club_id)
    b = o.breakdown
    return StorageOut(
        disk=DiskOut(
            level=o.status.level,
            total=o.status.total,
            used=o.status.used,
            free=o.status.free,
            free_percent=o.status.free_percent,
        ),
        database=b.database,
        uploads=b.uploads,
        uploads_files=b.uploads_files,
        backups=b.backups,
        other=b.other,
        areas=[AreaOut(area=a, bytes=s, files=f) for a, s, f in o.largest_areas],
        cloud=[
            QuotaOut(provider=q.provider_label_key, used=q.used, total=q.total, low=q.low)
            for q in o.quotas
        ],
        warn_percent=o.warn_percent,
        min_free_mb=o.min_free_mb,
    )


def widget_context(session: Session, ctx: ClubContext) -> dict[str, Any]:
    # The disk is the whole installation's: the super-administrator's page.
    if not ctx.actor.is_superadmin:
        return {}
    status = space_status(storage_settings())
    # "warning": the home page then does not call the day quiet.
    return {"status": status, "size": format_size, "warning": status.level in ("warn", "critical")}


@pass_context
def layout_banners(context: Any) -> Markup:
    """Super-administrator-only warning shown on every page while the disk or a cloud is
    low (its details page is his alone)."""
    actor: Actor | None = context.get("actor")
    settings = context.get("settings")
    if actor is None or not actor.is_superadmin or actor.club_id is None or settings is None:
        return Markup("")
    try:
        state = banner_state(get_db().session, settings, actor.club_id)
    except Exception:  # never break a page because of the banner
        return Markup("")
    if not state.show:
        return Markup("")
    tpl = context.environment.get_template("storage_monitor/_banner.html")
    gettext = context["_"]
    return Markup(  # noqa: S704 - rendered by the autoescaping environment
        tpl.render(
            _=gettext,
            state=state,
            free=format_size(state.status.free, gettext),
            quota_free=[
                (gettext(q.provider_label_key), format_size(q.free, gettext))
                for q in state.low_quotas
            ],
        )
    )


def install_template_globals() -> None:
    from app.core.web.templating import templates

    templates().env.globals["layout_banners"] = layout_banners
