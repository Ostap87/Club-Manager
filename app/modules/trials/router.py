"""Trials of the staff: the page ``/trials`` with its statistics, the form of a new trial,
the quick change of a status, the public links (administrators) and ``/api/v1/trials``."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import replace
from datetime import date
from typing import Annotated, Any

from fastapi import HTTPException, Query, Request
from fastapi.responses import Response
from sqlalchemy.orm import Session

from app.core.auth.deps import AdminActor, ClubCtx, DbSession, Perms, SettingsDep
from app.core.config import Settings
from app.core.context import ClubContext
from app.core.errors import ValidationFailed
from app.core.filters import QUICK, Field, FilterBar, Option, multi_params
from app.core.rbac.service import PermissionService
from app.core.watch import count_cards
from app.core.web.release import APIRouter
from app.core.web.templating import Page, PageDep, redirect
from app.modules.athletes.duplicates import PossibleDuplicates
from app.modules.athletes.filters import club_field, search_placeholder
from app.modules.athletes.schemas import DuplicatesOut
from app.modules.trials.models import SIMILAR_KEY, Trial, TrialLink, TrialSource
from app.modules.trials.public import PUBLIC_PATH, LinkService
from app.modules.trials.schemas import (
    LinkIn,
    LinkOut,
    StatsOut,
    TrialIn,
    TrialOut,
    TrialPatch,
)
from app.modules.trials.service import (
    MANUAL_STATUSES,
    NOTE_MAX,
    STATUS_TONE,
    STATUSES,
    TRIAL,
    TrialFilter,
    TrialRow,
    TrialService,
    sync_conversions,
)

web = APIRouter(include_in_schema=False)
api = APIRouter(tags=["trials"])

CONTACTS = "athlete.contacts"
FORM_FIELDS = (
    "athlete_id",
    "first_name",
    "last_name",
    "birth_date",
    "phone",
    "email",
    "parent_name",
    "parent_phone",
    "member_club_id",
    "group_id",
    "trial_date",
    "trial_time",
    "first_contact_on",
    "note",
)


def link_url(request: Request, settings: Settings, link: TrialLink) -> str:
    base = (settings.public_url or str(request.base_url)).rstrip("/")
    return f"{base}{PUBLIC_PATH}{link.token}"


def _sync(db: Session, ctx: ClubContext) -> None:
    """Conversions follow the memberships: bring the statuses up to date before reading."""
    if sync_conversions(db, ctx.club_id):
        db.commit()


def _out(row: TrialRow, perms: PermissionService) -> TrialOut:
    t, a = row.trial, row.athlete
    typed = t.request_data if perms.can_read(CONTACTS) else None
    if typed and row.similar_id and not row.similar_visible:
        # Somebody the viewer may not see: ``possible_duplicate`` says enough.
        typed = {k: v for k, v in typed.items() if k != SIMILAR_KEY} or None
    return TrialOut(
        id=t.id,
        athlete_id=a.id,
        athlete_name=f"{a.last_name} {a.first_name}",
        member_club_id=t.member_club_id,
        group_id=t.group_id,
        trial_date=t.trial_date,
        trial_time=t.trial_time,
        source=t.source,
        first_contact_on=t.first_contact_on,
        status=t.status,
        price=t.price,
        currency=t.currency,
        note=t.note,
        possible_duplicate=t.possible_duplicate,
        newcomer=row.newcomer,
        request_data=typed,
        created_at=t.created_at,
    )


# ---- web: the list ------------------------------------------------------------------------


def _params(request: Request) -> dict[str, str]:
    return {k: v for k, v in request.query_params.items()}


def _bar(page: Page, svc: TrialService, params: dict[str, list[str]]) -> FilterBar:
    text = page.t.gettext
    if params.get("newcomers", [""])[0].strip().lower() in ("true", "on"):
        params["newcomers"] = ["1"]  # as the API and older links write it
    statuses = tuple(Option(s, text(f"trials.status.{s}")) for s in STATUSES)
    sources = tuple(Option(s.value, text(f"trials.source.{s.value}")) for s in TrialSource)
    fields = [Field("status", text("trials.field.status"), "choice", statuses, place=QUICK)]
    # The address of this page names the member club in full.
    clubs = club_field(
        svc.member_clubs(),
        page.t,
        {"club": params.get("member_club", [])},
        text("trials.field.member_club"),
    )
    fields += [replace(c, param="member_club") for c in clubs]
    dates = text("trials.filter.dates")
    fields.append(
        Field("dates", dates, "dates", place="training", ends=("from", "to"), chip="{value}")
    )
    if groups := tuple(Option(i, name) for i, name in svc.filter_groups()):
        label = text("trials.field.group")
        fields.append(Field("group", label, "choice", groups, place="training"))
    label, only = text("trials.filter.who"), (Option("1", text("trials.filter.newcomers")),)
    fields.append(Field("newcomers", label, "choice", only, place="person", chip="{value}"))
    label = text("trials.filter.source")
    fields.append(Field("source", label, "choice", sources, place="other"))
    placeholder = text(search_placeholder(svc.perms))
    return FilterBar("trials", "/trials", fields, params, page.t, placeholder)


@web.get("/trials")
def trials_page(
    request: Request, page: PageDep, db: DbSession, ctx: ClubCtx, perms: Perms
) -> Response:
    perms.require(f"{TRIAL}.read")
    _sync(db, ctx)
    svc = TrialService(db, ctx, perms)
    bar = _bar(page, svc, multi_params(request.query_params.multi_items()))
    first, last = bar.days("dates")
    asked = {
        "from": first.isoformat() if first else "",
        "to": last.isoformat() if last else "",
        "member_club": bar.one("club"),
        "status": bar.one("status"),
        "newcomers": bar.one("newcomers"),
    }
    f = replace(
        TrialFilter.parse(asked, ctx.today()),
        group_id=bar.one("group"),
        source=bar.one("source"),
        q=bar.q,
    )
    # Whoever is looked for by name is looked for among all trials, not in the last month.
    wanted = f
    if first or last:
        # One end alone leaves the other open.
        wanted = replace(f, date_from=first or date.min, date_to=last or date.max)
    elif bar.q:
        wanted = replace(f, date_from=date.min, date_to=date.max)
    pager = bar.paginate(svc.ids(wanted))
    return page.render(
        "trials/list.html",
        bar=bar,
        pager=pager,
        rows=svc.of_ids(pager.rows),
        stats=svc.stats(f),
        f=f,
        manual=MANUAL_STATUSES,
        tones=STATUS_TONE,
        can_create=perms.can(f"{TRIAL}.create"),
        can_update=perms.can(f"{TRIAL}.update"),
        can_contacts=perms.can_read(CONTACTS),
        is_admin=ctx.actor.is_admin,
    )


def _form(
    page: Any,
    svc: TrialService,
    values: Mapping[str, Any],
    errors: dict[str, str] | None = None,
    needs: PossibleDuplicates | None = None,
) -> Response:
    return page.render(  # type: ignore[no-any-return]
        "trials/new.html",
        status_code=409 if needs else 422 if errors else 200,
        needs=needs,
        v=values,
        errors=errors or {},
        athletes=svc.athletes(str(values.get("athlete_id") or "")),
        groups=svc.groups(),
        clubs=svc.member_clubs(),
        note_max=NOTE_MAX,
        mode=values.get("mode") or "existing",
    )


@web.get("/trials/new")
def trial_new(
    page: PageDep,
    db: DbSession,
    ctx: ClubCtx,
    perms: Perms,
    athlete: str = "",
    group: str = "",
    day: str = "",
    time: str = "",
) -> Response:
    """``group``, ``day`` and ``time``: the form opened from a training (the action
    "add a trial"), filled in with it and ready for a new person."""
    perms.require(f"{TRIAL}.create")
    svc = TrialService(db, ctx, perms)
    values: dict[str, Any] = {"athlete_id": athlete[:26], "first_contact_on": ctx.today()}
    if group:
        values.update(group_id=group[:26], trial_date=day[:10], trial_time=time[:5])
        if perms.can("athlete.core.create"):
            values["mode"] = "new"
    return _form(page, svc, values)


@web.post("/trials/new")
async def trial_create(
    request: Request, page: PageDep, db: DbSession, ctx: ClubCtx, perms: Perms
) -> Response:
    perms.require(f"{TRIAL}.create")
    form = await request.form()
    values = {k: str(form.get(k) or "") for k in (*FORM_FIELDS, "mode")}
    raw = dict(values)
    if values.get("mode") == "new":
        raw["athlete_id"] = ""
    else:
        for k in ("first_name", "last_name", "birth_date", "phone", "email"):
            raw.pop(k, None)
        for k in ("parent_name", "parent_phone", "member_club_id"):
            raw.pop(k, None)
    svc = TrialService(db, ctx, perms)
    try:
        svc.create(raw, confirm_duplicate=str(form.get("confirm_duplicate") or ""))
    except PossibleDuplicates as exc:
        db.rollback()
        return _form(page, svc, values, needs=exc)
    except ValidationFailed as exc:
        db.rollback()
        return _form(page, svc, values, exc.errors)
    db.commit()
    return redirect("/trials", flash=("success", "trials.flash.created"))


# ---- web: the public links (administrators) ----------------------------------------------


@web.get("/trials/links")
def links_page(
    request: Request,
    page: PageDep,
    db: DbSession,
    ctx: ClubCtx,
    settings: SettingsDep,
    actor: AdminActor,
) -> Any:
    rows = LinkService(db, ctx).rows()
    urls = {r.link.id: link_url(request, settings, r.link) for r in rows if r.link}
    return page.render("trials/links.html", rows=rows, urls=urls)


@web.post("/trials/links")
async def links_switch_on(
    request: Request, db: DbSession, ctx: ClubCtx, actor: AdminActor
) -> Response:
    form = await request.form()
    member_club = str(form.get("member_club_id") or "") or None
    replace = form.get("replace") == "1"
    try:
        LinkService(db, ctx).switch_on(member_club, replace=replace)
    except ValidationFailed as exc:
        db.rollback()
        raise HTTPException(status_code=400) from exc
    db.commit()
    key = "trials.links.flash.replaced" if replace else "trials.links.flash.on"
    return redirect("/trials/links", flash=("success", key))


@web.post("/trials/links/{link_id}/off")
def links_switch_off(link_id: str, db: DbSession, ctx: ClubCtx, actor: AdminActor) -> Response:
    LinkService(db, ctx).switch_off(link_id)
    db.commit()
    return redirect("/trials/links", flash=("success", "trials.links.flash.off"))


def _back(raw: str) -> str:
    return raw if raw.startswith("/trials") and not raw.startswith("//") else "/trials"


@web.post("/trials/{trial_id}/status")
async def trial_status(
    trial_id: str, request: Request, page: PageDep, db: DbSession, ctx: ClubCtx, perms: Perms
) -> Response:
    perms.require(f"{TRIAL}.update")
    form = await request.form()
    svc = TrialService(db, ctx, perms)
    trial = svc.get(trial_id)
    try:
        svc.update(trial, {"status": str(form.get("status") or "")})
    except ValidationFailed as exc:
        db.rollback()
        raise HTTPException(status_code=400) from exc
    db.commit()
    if page.is_htmx:
        response = page.render(
            "trials/_row.html",
            r=svc.row(trial_id),
            manual=MANUAL_STATUSES,
            tones=STATUS_TONE,
            can_update=True,
            can_contacts=perms.can_read(CONTACTS),
            is_admin=ctx.actor.is_admin,
            back=_back(str(form.get("back") or "")),
        )
        return page.toast(response, "trials.flash.status")
    return redirect(_back(str(form.get("back") or "")), flash=("success", "trials.flash.status"))


@web.get("/trials/{trial_id}")
def trial_edit(trial_id: str, page: PageDep, db: DbSession, ctx: ClubCtx, perms: Perms) -> Any:
    perms.require(f"{TRIAL}.read")
    svc = TrialService(db, ctx, perms)
    row = svc.row(trial_id)
    t = row.trial
    return _edit(
        page,
        svc,
        row,
        {
            "trial_date": t.trial_date.isoformat() if t.trial_date else "",
            "trial_time": t.trial_time or "",
            "group_id": t.group_id or "",
            "note": t.note or "",
        },
    )


def _edit(
    page: Any,
    svc: TrialService,
    row: TrialRow,
    values: Mapping[str, Any],
    errors: dict[str, str] | None = None,
) -> Response:
    return page.render(  # type: ignore[no-any-return]
        "trials/edit.html",
        status_code=422 if errors else 200,
        r=row,
        v=values,
        errors=errors or {},
        groups=svc.groups(),
        note_max=NOTE_MAX,
        tones=STATUS_TONE,
        can_update=svc.perms.can(f"{TRIAL}.update"),
        can_contacts=svc.perms.can_read(CONTACTS),
        is_admin=svc.ctx.actor.is_admin,
    )


@web.post("/trials/{trial_id}")
async def trial_save(
    trial_id: str, request: Request, page: PageDep, db: DbSession, ctx: ClubCtx, perms: Perms
) -> Response:
    perms.require(f"{TRIAL}.update")
    form = await request.form()
    values = {k: str(form.get(k) or "") for k in ("trial_date", "trial_time", "group_id", "note")}
    svc = TrialService(db, ctx, perms)
    trial = svc.get(trial_id)
    try:
        svc.update(trial, values)
    except ValidationFailed as exc:
        db.rollback()
        return _edit(page, svc, svc.row(trial_id), values, exc.errors)
    db.commit()
    return redirect("/trials", flash=("success", "trials.flash.saved"))


@web.post("/trials/{trial_id}/delete")
def trial_delete(trial_id: str, db: DbSession, ctx: ClubCtx, actor: AdminActor) -> Response:
    svc = TrialService(db, ctx)
    svc.delete(svc.get(trial_id))
    db.commit()
    return redirect("/trials", flash=("success", "common.deleted"))


# ---- API ----------------------------------------------------------------------------------


@api.get("/trials", response_model=list[TrialOut])
def api_list(
    db: DbSession,
    ctx: ClubCtx,
    perms: Perms,
    date_from: str = "",
    date_to: str = "",
    member_club_id: str = "",
    status: str = "",
    newcomers: bool = False,
) -> list[TrialOut]:
    """Trials whose first contact or day is in the period (default: the last 30 days),
    within what the viewer sees. ``newcomers``: only the first trial of each newcomer of
    the period (as the stats count them)."""
    perms.require(f"{TRIAL}.read")
    _sync(db, ctx)
    f = TrialFilter.parse(
        {
            "from": date_from,
            "to": date_to,
            "member_club": member_club_id,
            "status": status,
            "newcomers": "1" if newcomers else "",
        },
        ctx.today(),
    )
    out = [_out(r, perms) for r in TrialService(db, ctx, perms).rows(f)]
    # What a person typed into the form is their contacts.
    count_cards(db, [t.athlete_id for t in out if set(t.request_data or {}) - {SIMILAR_KEY}])
    return out


@api.get("/trials/stats", response_model=StatsOut)
def api_stats(
    db: DbSession,
    ctx: ClubCtx,
    perms: Perms,
    date_from: str = "",
    date_to: str = "",
    member_club_id: str = "",
) -> StatsOut:
    """Requests, newcomers, held trials, no-shows and the conversion into memberships of
    a period, counted from the data every time."""
    perms.require(f"{TRIAL}.read")
    _sync(db, ctx)
    f = TrialFilter.parse(
        {"from": date_from, "to": date_to, "member_club": member_club_id}, ctx.today()
    )
    s = TrialService(db, ctx, perms).stats(f)
    return StatsOut(
        date_from=f.date_from,
        date_to=f.date_to,
        member_club_id=f.member_club_id or None,
        requests=s.requests,
        newcomers=s.newcomers,
        held=s.held,
        no_shows=s.no_shows,
        converted=s.converted if s.conversion_known else None,
        conversion_rate=s.rate if s.conversion_known else None,
        median_days_to_membership=s.median_days if s.conversion_known else None,
    )


def _link_out(
    request: Request, settings: Settings, link: TrialLink, *, stale: bool = False
) -> LinkOut:
    return LinkOut(
        id=link.id,
        member_club_id=link.member_club_id,
        url=link_url(request, settings, link),
        is_active=link.is_active,
        stale=stale,
    )


@api.get("/trials/links", response_model=list[LinkOut])
def api_links(
    request: Request, db: DbSession, ctx: ClubCtx, settings: SettingsDep, actor: AdminActor
) -> list[LinkOut]:
    """The active public links (administrators); ``stale``: no longer opens, only switching
    off is left."""
    return [
        _link_out(request, settings, r.link, stale=r.stale)
        for r in LinkService(db, ctx).rows()
        if r.link
    ]


@api.post("/trials/links", response_model=LinkOut, status_code=201)
def api_link_on(
    body: LinkIn,
    request: Request,
    db: DbSession,
    ctx: ClubCtx,
    settings: SettingsDep,
    actor: AdminActor,
) -> LinkOut:
    """Switch the link of a member club on; ``replace``: a new address, the old one stops
    working at once."""
    link = LinkService(db, ctx).switch_on(body.member_club_id, replace=body.replace)
    db.commit()
    return _link_out(request, settings, link)


@api.delete("/trials/links/{link_id}", status_code=204)
def api_link_off(link_id: str, db: DbSession, ctx: ClubCtx, actor: AdminActor) -> Response:
    LinkService(db, ctx).switch_off(link_id)
    db.commit()
    return Response(status_code=204)


@api.post(
    "/trials", response_model=TrialOut, status_code=201, responses={409: {"model": DuplicatesOut}}
)
def api_create(
    body: TrialIn,
    db: DbSession,
    ctx: ClubCtx,
    perms: Perms,
    confirm_duplicate: Annotated[
        bool, Query(description="Create the person although the club has a possible duplicate")
    ] = False,
) -> TrialOut:
    """409 when the new ``person`` looks like an athlete of the club: send the
    ``athlete_id`` of that one, or ``confirm_duplicate=true``."""
    raw: dict[str, Any] = body.model_dump(exclude={"person"}, exclude_none=True)
    if body.person is not None and not body.athlete_id:
        raw.update(body.person.model_dump(exclude_none=True))
    elif not body.athlete_id:
        raise ValidationFailed({"athlete_id": "trials.error.athlete"})
    svc = TrialService(db, ctx, perms)
    trial = svc.create(raw, confirm_duplicate=confirm_duplicate)
    db.commit()
    return _out(svc.row(trial.id), perms)


@api.get("/trials/{trial_id}", response_model=TrialOut)
def api_get(trial_id: str, db: DbSession, ctx: ClubCtx, perms: Perms) -> TrialOut:
    return _out(TrialService(db, ctx, perms).row(trial_id), perms)


@api.patch("/trials/{trial_id}", response_model=TrialOut)
def api_patch(
    trial_id: str, body: TrialPatch, db: DbSession, ctx: ClubCtx, perms: Perms
) -> TrialOut:
    svc = TrialService(db, ctx, perms)
    perms.require(f"{TRIAL}.update")
    trial = svc.get(trial_id)
    svc.update(trial, body.model_dump(exclude_unset=True))
    db.commit()
    return _out(svc.row(trial_id), perms)


@api.delete("/trials/{trial_id}", status_code=204)
def api_delete(trial_id: str, db: DbSession, ctx: ClubCtx, actor: AdminActor) -> Response:
    svc = TrialService(db, ctx)
    trial: Trial = svc.get(trial_id)
    svc.delete(trial)
    db.commit()
    return Response(status_code=204)
