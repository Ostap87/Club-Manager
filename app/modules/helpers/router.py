"""Helpers: web pages (own list, shared lists, form, detail, access), CSV export, the
athlete header badge and the JSON API. Every route goes through :class:`HelperService`,
which enforces the owner/share privacy rules."""

from __future__ import annotations

from typing import Annotated, Any

from fastapi import Query, Request
from fastapi.responses import JSONResponse, Response
from sqlalchemy.orm import Session
from starlette.datastructures import FormData

from app.core.audit.service import record
from app.core.auth.confirm import Confirmed
from app.core.auth.deps import ClubCtx, DbSession, SettingsDep
from app.core.config import get_settings
from app.core.context import ClubContext
from app.core.errors import ValidationFailed
from app.core.filters import QUICK, Field, FilterBar, Option, multi_params
from app.core.i18n import get_translator
from app.core.tenancy import NotFound
from app.core.vcard import Contact
from app.core.watch import count_export
from app.core.web.contacts import (
    CONTACT_RESPONSES,
    ContactFormat,
    contact_page,
    contact_response,
)
from app.core.web.release import APIRouter
from app.core.web.templating import Page, PageDep, redirect
from app.modules.athletes.domain import format_phone
from app.modules.athletes.extensions import HeaderBadge
from app.modules.athletes.models import Athlete
from app.modules.helpers.models import Helper, HelperShare
from app.modules.helpers.schemas import (
    HelperCreate,
    HelperIn,
    HelperOut,
    IncomingShareOut,
    ShareIn,
    ShareOut,
)
from app.modules.helpers.service import AREAS, LEVELS, HelperService

web = APIRouter(include_in_schema=False)
api = APIRouter(tags=["helpers"])


def _svc(db: Session, ctx: ClubContext, settings: Any) -> HelperService:
    svc = HelperService(db, ctx, region=settings.phone_default_region)
    svc.require_module()
    return svc


def _form_values(form: FormData) -> dict[str, Any]:
    values: dict[str, Any] = {
        k: v for k, v in form.items() if isinstance(v, str) and k not in ("csrf_token", "areas")
    }
    values["areas"] = [a for a in form.getlist("areas") if isinstance(a, str)]
    values["is_active"] = form.get("is_active") == "1"
    return values


# ---- athlete header badge -------------------------------------------------------------


def header_badges(session: Session, ctx: ClubContext, athlete: Athlete) -> list[HeaderBadge]:
    """A badge under the athlete's name, only for viewers who can see a linked entry."""
    if not ctx.actor.user_id:
        return []
    if not HelperService(session, ctx).linked_to(athlete.id):
        return []
    t = get_translator(get_settings().default_locale)
    return [
        HeaderBadge(
            label=t.gettext("helpers.badge"), color="violet", title=t.gettext("helpers.badge.title")
        )
    ]


# ---- web: lists -------------------------------------------------------------------------


@web.get("/helpers")
def helpers_page(
    request: Request, page: PageDep, db: DbSession, ctx: ClubCtx, settings: SettingsDep
) -> Response:
    svc = _svc(db, ctx, settings)
    t = page.t
    areas = tuple(Option(a, t.gettext(f"helpers.area.{a}")) for a in AREAS)
    archive = (Option("1", t.gettext("helpers.show_archived")),)
    bar = FilterBar(
        "helpers",
        "/helpers",
        [
            Field("area", t.gettext("helpers.field.areas"), "choice", areas, QUICK),
            Field(
                "archived",
                t.gettext("helpers.filter.which"),
                "choice",
                archive,
                QUICK,
                chip="{value}",
                everything=t.gettext("helpers.filter.current"),
            ),
        ],
        multi_params(request.query_params.multi_items()),
        t,
        t.gettext("helpers.search"),
    )
    archived = bar.one("archived") == "1"
    mine = svc.entries(q=bar.q, area=bar.one("area"), archived=archived)
    shared = svc.shared_with_me()
    return page.render(
        "helpers/list.html",
        helpers=mine,
        groups=svc.grouped(mine),
        shared=shared,
        bar=bar,
        archived=archived,
        share_count=len(svc.my_shares()),
        fmt_phone=format_phone,
    )


@web.get("/helpers/export.csv")
def helpers_export(
    db: DbSession, ctx: ClubCtx, settings: SettingsDep, page: PageDep, _confirmed: Confirmed
) -> Response:
    svc = _svc(db, ctx, settings)
    data, _rows = svc.export_csv(page.t)
    db.commit()
    stamp = ctx.today().strftime("%Y%m%d")
    return Response(
        data,
        media_type="text/csv; charset=utf-8",
        headers={"Content-Disposition": f'attachment; filename="helpers-{stamp}.csv"'},
    )


@web.get("/helpers/athlete-options")
def helpers_athlete_options(
    db: DbSession, ctx: ClubCtx, settings: SettingsDep, q: Annotated[str, Query()] = ""
) -> Response:
    svc = _svc(db, ctx, settings)
    return JSONResponse(svc.athlete_options(q))


# ---- web: form ----------------------------------------------------------------------------


def _helper_values(h: Helper) -> dict[str, Any]:
    return {
        "first_name": h.first_name,
        "last_name": h.last_name or "",
        "phone": format_phone(h.phone),
        "telegram": f"@{h.telegram}" if h.telegram else "",
        "email": h.email or "",
        "areas": list(h.areas or []),
        "notes": h.notes or "",
        "organization": h.organization or "",
        "position": h.position or "",
        "place": h.place or "",
        "is_active": h.is_active,
        "athlete_id": h.athlete_id or "",
    }


def _form_page(
    page: Page,
    svc: HelperService,
    *,
    helper: Helper | None,
    owner_user_id: str,
    values: dict[str, Any],
    errors: dict[str, str] | None = None,
    status: int = 200,
) -> Response:
    athlete = svc.athlete(values.get("athlete_id") or None)
    names = svc.user_names([owner_user_id])
    return page.render(
        "helpers/form.html",
        status_code=status,
        helper=helper,
        v=values,
        errors=errors or {},
        areas=AREAS,
        owner_user_id=owner_user_id,
        owner_name=names.get(owner_user_id, ""),
        own_list=owner_user_id == svc.me,
        athlete_name=athlete.full_name if athlete else "",
        can_pick_athlete=svc.can_read_athletes(),
    )


@web.get("/helpers/new")
def helper_new(
    page: PageDep,
    db: DbSession,
    ctx: ClubCtx,
    settings: SettingsDep,
    owner: Annotated[str, Query()] = "",
) -> Response:
    svc = _svc(db, ctx, settings)
    owner_id = owner or svc.me
    svc.require_write(owner_id)
    values = {"areas": [], "is_active": True}
    return _form_page(page, svc, helper=None, owner_user_id=owner_id, values=values)


@web.post("/helpers")
async def helper_create(
    request: Request, page: PageDep, db: DbSession, ctx: ClubCtx, settings: SettingsDep
) -> Response:
    svc = _svc(db, ctx, settings)
    form = await request.form()
    values = _form_values(form)
    owner_id = str(form.get("owner_user_id") or "") or svc.me
    try:
        h = svc.create(values, owner_user_id=owner_id)
    except ValidationFailed as exc:
        db.rollback()
        return _form_page(
            page,
            svc,
            helper=None,
            owner_user_id=owner_id,
            values=values,
            errors=exc.errors,
            status=422,
        )
    db.commit()
    return redirect(f"/helpers/{h.id}", flash=("success", "helpers.flash.created"))


@web.get("/helpers/access")
def helpers_access(page: PageDep, db: DbSession, ctx: ClubCtx, settings: SettingsDep) -> Response:
    svc = _svc(db, ctx, settings)
    return _access_page(page, svc)


def _access_page(
    page: Page, svc: HelperService, errors: dict[str, str] | None = None, status: int = 200
) -> Response:
    shares = svc.my_shares()
    candidates = svc.share_candidates()
    names = {u.id: u.display_name for u in candidates}
    names.update(
        svc.user_names(s.grantee_user_id for s in shares if s.grantee_user_id not in names)
    )
    shared_ids = {s.grantee_user_id for s in shares}
    return page.render(
        "helpers/access.html",
        status_code=status,
        shares=shares,
        names=names,
        candidates=[u for u in candidates if u.id not in shared_ids],
        levels=LEVELS,
        errors=errors or {},
    )


@web.post("/helpers/access")
async def helpers_share(
    request: Request, page: PageDep, db: DbSession, ctx: ClubCtx, settings: SettingsDep
) -> Response:
    svc = _svc(db, ctx, settings)
    form = await request.form()
    try:
        svc.share(str(form.get("grantee_user_id") or ""), str(form.get("level") or ""))
    except ValidationFailed as exc:
        db.rollback()
        return _access_page(page, svc, exc.errors, 422)
    db.commit()
    return redirect("/helpers/access", flash=("success", "helpers.flash.shared"))


@web.post("/helpers/access/{share_id}/revoke")
def helpers_revoke(share_id: str, db: DbSession, ctx: ClubCtx, settings: SettingsDep) -> Response:
    svc = _svc(db, ctx, settings)
    svc.revoke(svc.get_share(share_id))
    db.commit()
    return redirect("/helpers/access", flash=("success", "helpers.flash.revoked"))


# ---- web: one helper ------------------------------------------------------------------


@web.get("/helpers/{helper_id}")
def helper_detail(
    helper_id: str, page: PageDep, db: DbSession, ctx: ClubCtx, settings: SettingsDep
) -> Response:
    svc = _svc(db, ctx, settings)
    h = svc.get(helper_id)
    athlete = svc.athlete(h.athlete_id)
    return page.render(
        "helpers/detail.html",
        h=h,
        owner_name=svc.user_names([h.owner_user_id]).get(h.owner_user_id, ""),
        own_list=h.owner_user_id == svc.me,
        level=svc.access(h.owner_user_id),
        can_edit=svc.can_write(h.owner_user_id),
        athlete=athlete,
        phone=format_phone(h.phone),
    )


def _contact(svc: HelperService, helper_id: str, what: str) -> Contact:
    """The entry for a phone's address book, for those who see the list it is in (404 for
    anybody else). Logged as an export without the data: the entry is private to the list."""
    h = svc.get(helper_id)
    if h.deleted_at is not None or not h.phone:
        raise NotFound(f"phone of helper {helper_id}")
    record(svc.session, "export", "helper", h.id, summary=f"contact {what}")
    count_export(svc.session, 1)
    svc.session.commit()
    return Contact(
        name=h.full_name,
        family=h.last_name or "",
        given=h.first_name,
        phone=h.phone,
        email=h.email or "",
        organization=h.organization or "",
        title=h.position or "",
    )


@web.get("/helpers/{helper_id}/contact")
def helper_contact(
    helper_id: str, page: PageDep, db: DbSession, ctx: ClubCtx, settings: SettingsDep
) -> Response:
    contact = _contact(_svc(db, ctx, settings), helper_id, "qr")
    return contact_page(
        page,
        contact,
        vcf=f"/helpers/{helper_id}/contact.vcf",
        back=f"/helpers/{helper_id}",
        shown_phone=format_phone(contact.phone),
    )


@web.get("/helpers/{helper_id}/contact.vcf")
def helper_contact_file(
    helper_id: str, db: DbSession, ctx: ClubCtx, settings: SettingsDep
) -> Response:
    return contact_response(_contact(_svc(db, ctx, settings), helper_id, "vcf"), "vcf")


@web.get("/helpers/{helper_id}/edit")
def helper_edit(
    helper_id: str, page: PageDep, db: DbSession, ctx: ClubCtx, settings: SettingsDep
) -> Response:
    svc = _svc(db, ctx, settings)
    h = svc.get(helper_id)
    svc.require_write(h.owner_user_id)
    return _form_page(page, svc, helper=h, owner_user_id=h.owner_user_id, values=_helper_values(h))


@web.post("/helpers/{helper_id}")
async def helper_update(
    helper_id: str,
    request: Request,
    page: PageDep,
    db: DbSession,
    ctx: ClubCtx,
    settings: SettingsDep,
) -> Response:
    svc = _svc(db, ctx, settings)
    h = svc.get(helper_id)
    values = _form_values(await request.form())
    try:
        svc.update(h, values)
    except ValidationFailed as exc:
        db.rollback()
        return _form_page(
            page,
            svc,
            helper=h,
            owner_user_id=h.owner_user_id,
            values=values,
            errors=exc.errors,
            status=422,
        )
    db.commit()
    return redirect(f"/helpers/{h.id}", flash=("success", "helpers.flash.saved"))


@web.post("/helpers/{helper_id}/archive")
def helper_archive(helper_id: str, db: DbSession, ctx: ClubCtx, settings: SettingsDep) -> Response:
    svc = _svc(db, ctx, settings)
    h = svc.archive(svc.get(helper_id))
    db.commit()
    return redirect(f"/helpers/{h.id}", flash=("success", "helpers.flash.archived"))


@web.post("/helpers/{helper_id}/restore")
def helper_restore(helper_id: str, db: DbSession, ctx: ClubCtx, settings: SettingsDep) -> Response:
    svc = _svc(db, ctx, settings)
    h = svc.restore(svc.get(helper_id))
    db.commit()
    return redirect(f"/helpers/{h.id}", flash=("success", "helpers.flash.restored"))


# ---- API --------------------------------------------------------------------------------


def _out(svc: HelperService, h: Helper) -> HelperOut:
    return HelperOut(
        id=h.id,
        owner_user_id=h.owner_user_id,
        first_name=h.first_name,
        last_name=h.last_name,
        phone=h.phone,
        telegram=h.telegram,
        email=h.email,
        areas=list(h.areas or []),
        notes=h.notes,
        organization=h.organization,
        position=h.position,
        place=h.place,
        is_active=h.is_active,
        athlete_id=h.athlete_id,
        archived=h.deleted_at is not None,
        can_edit=svc.can_write(h.owner_user_id),
        created_at=h.created_at,
        updated_at=h.updated_at,
    )


def _share_out(s: HelperShare, names: dict[str, str]) -> ShareOut:
    return ShareOut(
        id=s.id,
        owner_user_id=s.owner_user_id,
        grantee_user_id=s.grantee_user_id,
        grantee_name=names.get(s.grantee_user_id, ""),
        level=s.level,
        created_at=s.created_at,
    )


@api.get("/helpers", response_model=list[HelperOut])
def api_helpers(
    db: DbSession,
    ctx: ClubCtx,
    settings: SettingsDep,
    owner_user_id: str | None = None,
    q: str = "",
    area: str = "",
    archived: bool = False,
) -> list[HelperOut]:
    """Your own list, or (``owner_user_id``) a list shared with you."""
    svc = _svc(db, ctx, settings)
    return [_out(svc, h) for h in svc.entries(owner_user_id, q=q, area=area, archived=archived)]


@api.post("/helpers", response_model=HelperOut, status_code=201)
def api_helper_create(
    body: HelperCreate, db: DbSession, ctx: ClubCtx, settings: SettingsDep
) -> HelperOut:
    svc = _svc(db, ctx, settings)
    data = body.model_dump(exclude_unset=True)
    owner = data.pop("owner_user_id", None)
    h = svc.create(data, owner_user_id=owner)
    db.commit()
    return _out(svc, h)


@api.get("/helpers/shares", response_model=list[ShareOut])
def api_shares(db: DbSession, ctx: ClubCtx, settings: SettingsDep) -> list[ShareOut]:
    """Users you shared your list with."""
    svc = _svc(db, ctx, settings)
    shares = svc.my_shares()
    names = svc.user_names(s.grantee_user_id for s in shares)
    return [_share_out(s, names) for s in shares]


@api.post("/helpers/shares", response_model=ShareOut, status_code=201)
def api_share(body: ShareIn, db: DbSession, ctx: ClubCtx, settings: SettingsDep) -> ShareOut:
    """Share your list with a user of the club (or change their level)."""
    svc = _svc(db, ctx, settings)
    s = svc.share(body.grantee_user_id, body.level)
    db.commit()
    return _share_out(s, svc.user_names([s.grantee_user_id]))


@api.delete("/helpers/shares/{share_id}", status_code=204)
def api_revoke(share_id: str, db: DbSession, ctx: ClubCtx, settings: SettingsDep) -> Response:
    svc = _svc(db, ctx, settings)
    svc.revoke(svc.get_share(share_id))
    db.commit()
    return Response(status_code=204)


@api.get("/helpers/shared-with-me", response_model=list[IncomingShareOut])
def api_shared_with_me(
    db: DbSession, ctx: ClubCtx, settings: SettingsDep
) -> list[IncomingShareOut]:
    svc = _svc(db, ctx, settings)
    return [
        IncomingShareOut(
            owner_user_id=s.owner_user_id,
            owner_name=s.owner_name,
            level=s.level,
            helpers=[_out(svc, h) for h in s.helpers],
        )
        for s in svc.shared_with_me()
    ]


@api.get("/helpers/{helper_id}", response_model=HelperOut)
def api_helper(helper_id: str, db: DbSession, ctx: ClubCtx, settings: SettingsDep) -> HelperOut:
    svc = _svc(db, ctx, settings)
    return _out(svc, svc.get(helper_id))


@api.get("/helpers/{helper_id}/contact.{fmt}", response_class=Response, responses=CONTACT_RESPONSES)
def api_helper_contact(
    helper_id: str, fmt: ContactFormat, db: DbSession, ctx: ClubCtx, settings: SettingsDep
) -> Response:
    """The entry for a phone: ``vcf`` (vCard 3.0) or ``svg`` (its QR code)."""
    what = "vcf" if fmt == "vcf" else "qr"
    return contact_response(_contact(_svc(db, ctx, settings), helper_id, what), fmt)


@api.patch("/helpers/{helper_id}", response_model=HelperOut)
def api_helper_update(
    helper_id: str, body: HelperIn, db: DbSession, ctx: ClubCtx, settings: SettingsDep
) -> HelperOut:
    svc = _svc(db, ctx, settings)
    h = svc.update(svc.get(helper_id), body.model_dump(exclude_unset=True), partial=True)
    db.commit()
    return _out(svc, h)


@api.post("/helpers/{helper_id}/archive", response_model=HelperOut)
def api_helper_archive(
    helper_id: str, db: DbSession, ctx: ClubCtx, settings: SettingsDep
) -> HelperOut:
    svc = _svc(db, ctx, settings)
    h = svc.archive(svc.get(helper_id))
    db.commit()
    return _out(svc, h)


@api.post("/helpers/{helper_id}/restore", response_model=HelperOut)
def api_helper_restore(
    helper_id: str, db: DbSession, ctx: ClubCtx, settings: SettingsDep
) -> HelperOut:
    svc = _svc(db, ctx, settings)
    h = svc.restore(svc.get(helper_id))
    db.commit()
    return _out(svc, h)
