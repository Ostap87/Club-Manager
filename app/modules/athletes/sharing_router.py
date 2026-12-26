"""Club-to-club sharing pages and API (``/sharing``, ``/api/v1/athlete-shares``)."""

from __future__ import annotations

from collections.abc import Mapping
from datetime import date
from itertools import groupby
from typing import Any

from fastapi import Request
from fastapi.responses import Response
from pydantic import BaseModel
from sqlalchemy import select

from app.core.auth.confirm import Confirmed
from app.core.auth.deps import ClubCtx, DbSession, Perms, SettingsDep
from app.core.errors import ValidationFailed
from app.core.filters import FilterBar, multi_params
from app.core.i18n import Translator, get_translator
from app.core.rbac.permissions import resources
from app.core.rbac.service import PermissionDenied
from app.core.reports import format_value, to_cell, to_csv
from app.core.search import matches, words
from app.core.watch import count_cards
from app.core.web.release import APIRouter
from app.core.web.templating import PageDep, redirect
from app.modules.athletes.models import Athlete, AthleteShare
from app.modules.athletes.service import CONTACTS
from app.modules.athletes.sharing import SHARE, ShareService, share_summaries

web = APIRouter(include_in_schema=False)
api = APIRouter(prefix="/athlete-shares", tags=["athlete-shares"])


def _svc(db: Any, ctx: Any, perms: Any, t: Any) -> ShareService:
    return ShareService(db, ctx, perms, t)


def _require_any(svc: ShareService) -> None:
    if not (svc.can_view_incoming() or svc.can_manage()):
        raise PermissionDenied(f"{SHARE}.read")


# ---- web ------------------------------------------------------------------------------


@web.get("/sharing")
def sharing_page(page: PageDep, db: DbSession, ctx: ClubCtx, perms: Perms) -> Response:
    svc = _svc(db, ctx, perms, page.t)
    _require_any(svc)
    return page.render(
        "athletes/sharing.html",
        incoming=share_summaries(svc.incoming(), svc),
        outgoing=share_summaries(svc.outgoing(), svc) if svc.can_manage() else [],
        can_manage=svc.can_manage(),
        my_clubs=svc.my_clubs(),
        today=svc.today,
    )


def _form(
    page: Any,
    svc: ShareService,
    *,
    share: AthleteShare | None,
    v: Mapping[str, Any],
    errors: Mapping[str, str],
) -> Response:
    sources = svc.source_clubs()
    source_ids = [c.id for c in sources]
    athletes = (
        list(
            svc.session.scalars(
                select(Athlete)
                .where(
                    Athlete.club_id == svc.ctx.club_id,
                    Athlete.deleted_at.is_(None),
                    Athlete.member_club_id.in_(source_ids),
                )
                .order_by(Athlete.sort_name)
            ).unique()
        )
        if source_ids
        else []
    )
    label = {r.key: r.label_key for r in resources.all()}
    shareable = svc.shareable_columns()
    first: dict[str, int] = {}
    for c in shareable:
        first.setdefault(c.resource, c.order)
    cols = sorted(shareable, key=lambda c: (first[c.resource], c.resource, c.order))
    groups = [
        (label.get(res, res), list(items)) for res, items in groupby(cols, key=lambda c: c.resource)
    ]
    return page.render(
        "athletes/sharing_form.html",
        status_code=422 if errors else 200,
        share=share,
        sources=sources,
        targets=svc.target_clubs(),
        athletes=athletes,
        groups=groups,
        v=v,
        errors=dict(errors),
    )


def _values(share: AthleteShare | None, form: Any = None) -> dict[str, Any]:
    if form is not None:
        return {
            "title": form.get("title") or "",
            "note": form.get("note") or "",
            "from_club": form.get("from_club") or "",
            "targets": [str(x) for x in form.getlist("targets")],
            "fields": [str(x) for x in form.getlist("fields")],
            "athletes": [str(x) for x in form.getlist("athletes")],
            "all_athletes": form.get("all_athletes") == "true",
            "expires_on": form.get("expires_on") or "",
        }
    if share is None:
        return {"all_athletes": True, "fields": ["full_name"], "targets": [], "athletes": []}
    return {
        "title": share.title,
        "note": share.note or "",
        "from_club": share.from_member_club_id,
        "targets": [c.id for c in share.targets],
        "fields": share.field_keys,
        "athletes": [a.id for a in share.athletes],
        "all_athletes": share.all_athletes,
        "expires_on": share.expires_on.isoformat() if share.expires_on else "",
    }


@web.get("/sharing/new")
def sharing_new(page: PageDep, db: DbSession, ctx: ClubCtx, perms: Perms) -> Response:
    svc = _svc(db, ctx, perms, page.t)
    if not svc.can_manage():
        raise PermissionDenied(f"{SHARE}.update")
    v = _values(None)
    sources = svc.source_clubs()
    if len(sources) == 1:
        v["from_club"] = sources[0].id
    return _form(page, svc, share=None, v=v, errors={})


@web.post("/sharing")
async def sharing_create(
    request: Request, page: PageDep, db: DbSession, ctx: ClubCtx, perms: Perms
) -> Response:
    svc = _svc(db, ctx, perms, page.t)
    v = _values(None, await request.form())
    try:
        share = svc.create(v)
    except ValidationFailed as exc:
        db.rollback()
        return _form(page, svc, share=None, v=v, errors=exc.errors)
    db.commit()
    return redirect(f"/sharing/{share.id}", flash=("success", "athletes.sharing.flash.saved"))


@web.get("/sharing/{share_id}/edit")
def sharing_edit(
    share_id: str, page: PageDep, db: DbSession, ctx: ClubCtx, perms: Perms
) -> Response:
    svc = _svc(db, ctx, perms, page.t)
    share = svc.get(share_id)
    svc._require_manage(share)
    return _form(page, svc, share=share, v=_values(share), errors={})


@web.post("/sharing/{share_id}")
async def sharing_update(
    share_id: str, request: Request, page: PageDep, db: DbSession, ctx: ClubCtx, perms: Perms
) -> Response:
    svc = _svc(db, ctx, perms, page.t)
    share = svc.get(share_id)
    v = _values(None, await request.form())
    try:
        svc.update(share, v)
    except ValidationFailed as exc:
        db.rollback()
        return _form(page, svc, share=share, v=v, errors=exc.errors)
    db.commit()
    return redirect(f"/sharing/{share.id}", flash=("success", "athletes.sharing.flash.saved"))


@web.post("/sharing/{share_id}/toggle")
def sharing_toggle(
    share_id: str, page: PageDep, db: DbSession, ctx: ClubCtx, perms: Perms
) -> Response:
    svc = _svc(db, ctx, perms, page.t)
    share = svc.get(share_id)
    svc.set_active(share, not share.is_active)
    db.commit()
    key = "athletes.sharing.flash.resumed" if share.is_active else "athletes.sharing.flash.paused"
    return redirect("/sharing", flash=("success", key))


@web.post("/sharing/{share_id}/delete")
def sharing_delete(
    share_id: str, page: PageDep, db: DbSession, ctx: ClubCtx, perms: Perms
) -> Response:
    svc = _svc(db, ctx, perms, page.t)
    svc.delete(svc.get(share_id))
    db.commit()
    return redirect("/sharing", flash=("success", "athletes.sharing.flash.deleted"))


def _shown(value: Any, t: Translator) -> str:
    """The text of a cell of the table; yes and no are not searched."""
    return "" if isinstance(value, bool) else format_value(value, t)


@web.get("/sharing/{share_id}")
def sharing_view(
    share_id: str, request: Request, page: PageDep, db: DbSession, ctx: ClubCtx, perms: Perms
) -> Response:
    svc = _svc(db, ctx, perms, page.t)
    share = svc.get(share_id)
    table = svc.table(share)
    mine = svc.my_clubs()
    bar = FilterBar(
        "share",
        f"/sharing/{share.id}",
        (),
        multi_params(request.query_params.multi_items()),
        page.t,
        page.t.gettext("athletes.sharing.search_table"),
    )
    # Only what the table shows is searched: the club shared nothing else.
    rows = [vals for _a, vals in table.rows]
    if bar.q:
        terms = words(bar.q)
        rows = [v for v in rows if terms and matches(terms, *(_shown(x, page.t) for x in v))]
    pager = bar.paginate(rows)
    return page.render(
        "athletes/sharing_view.html",
        share=share,
        columns=table.columns,
        bar=bar,
        pager=pager,
        any_rows=bool(table.rows),
        can_export=svc.can_export(),
        rows=[
            [to_cell(v, c.kind, page.t) for c, v in zip(table.columns, vals, strict=True)]
            for vals in pager.rows
        ],
        can_manage=svc.is_admin or (svc.can_manage() and share.from_member_club_id in mine),
        live=share.is_live(svc.today),
    )


@web.get("/sharing/{share_id}/csv")
def sharing_csv(
    share_id: str, page: PageDep, db: DbSession, ctx: ClubCtx, perms: Perms, _confirmed: Confirmed
) -> Response:
    svc = _svc(db, ctx, perms, page.t)
    share = svc.get(share_id)
    table = svc.table(share)
    svc.log_export(table)
    db.commit()
    stamp = svc.today.strftime("%Y%m%d")
    return Response(
        to_csv(table.columns, table.rows, page.t),
        media_type="text/csv; charset=utf-8",
        headers={"Content-Disposition": f'attachment; filename="share-{stamp}.csv"'},
    )


# ---- JSON API -------------------------------------------------------------------------


class ShareOut(BaseModel):
    id: str
    title: str
    from_club: str
    targets: list[str]
    fields: list[str]
    all_athletes: bool
    expires_on: date | None
    is_active: bool
    athletes_count: int


class ShareColumnOut(BaseModel):
    key: str
    label: str
    kind: str


class ShareRowsOut(BaseModel):
    share: ShareOut
    columns: list[ShareColumnOut]
    rows: list[dict[str, str]]


def _share_out(s: AthleteShare, svc: ShareService) -> ShareOut:
    return ShareOut(
        id=s.id,
        title=s.title,
        from_club=s.from_club.label if s.from_club else "",
        targets=[c.label for c in s.targets],
        fields=s.field_keys,
        all_athletes=s.all_athletes,
        expires_on=s.expires_on,
        is_active=s.is_active,
        athletes_count=len(svc.athletes_of(s)),
    )


@api.get("", response_model=dict[str, list[ShareOut]])
def api_shares(
    db: DbSession, ctx: ClubCtx, perms: Perms, settings: SettingsDep
) -> dict[str, list[ShareOut]]:
    svc = _svc(db, ctx, perms, get_translator(settings.default_locale))
    _require_any(svc)
    return {
        "incoming": [_share_out(s, svc) for s in svc.incoming()],
        "outgoing": [_share_out(s, svc) for s in svc.outgoing()] if svc.can_manage() else [],
    }


@api.get("/{share_id}/rows", response_model=ShareRowsOut)
def api_share_rows(
    share_id: str, db: DbSession, ctx: ClubCtx, perms: Perms, settings: SettingsDep
) -> ShareRowsOut:
    t = get_translator(settings.default_locale)
    svc = _svc(db, ctx, perms, t)
    share = svc.get(share_id)
    table = svc.table(share)
    ids = [a.id for a, _vals in table.rows]
    out = ShareRowsOut(
        share=_share_out(share, svc),
        columns=[
            ShareColumnOut(key=c.key, label=t.gettext(c.label_key), kind=c.kind)
            for c in table.columns
        ],
        rows=[
            {c.key: format_value(v, t) for c, v in zip(table.columns, vals, strict=True)}
            for _a, vals in table.rows
        ],
    )
    if any(c.resource == CONTACTS for c in table.columns):
        count_cards(db, ids)
    return out
