"""Tournament pages, results overview, athlete profile section, timeline and API."""

from __future__ import annotations

from datetime import date, timedelta
from typing import Annotated, Any

from fastapi import APIRouter, Query, Request
from fastapi.responses import Response
from sqlalchemy import extract
from sqlalchemy.orm import Session

from app.core.auth.deps import AdminActor, ClubCtx, DbSession, Perms
from app.core.context import ClubContext
from app.core.errors import ValidationFailed
from app.core.modules.registry import ModuleAccess, registry
from app.core.storage import StorageDep
from app.core.tenancy import NotFound
from app.core.ui import module_hidden
from app.core.web.paging import paginate
from app.core.web.templating import PageDep, redirect
from app.modules.athletes.domain import age_on
from app.modules.athletes.extensions import TimelineEntry, in_cabinet
from app.modules.athletes.models import Athlete, AthleteStatus
from app.modules.athletes.record_routes import form_values, mount_record_routes
from app.modules.athletes.service import (
    CORE,
    WEIGHT,
    AthleteService,
    DisciplineService,
    MemberClubService,
)
from app.modules.competitions import weight
from app.modules.competitions.extensions import TOURNAMENT_SECTION, TournamentSection
from app.modules.competitions.history import tournament_href
from app.modules.competitions.models import (
    Registration,
    RegistrationStatus,
    Result,
    Tournament,
    TournamentLevel,
)
from app.modules.competitions.requests import NOTE_MAX, StaffRequests
from app.modules.competitions.schemas import (
    RegistrationIn,
    RegistrationOut,
    ResultIn,
    ResultOut,
    TournamentIn,
    TournamentOut,
    WeightCheckOut,
)
from app.modules.competitions.service import (
    MEDAL_COLORS,
    PLACES,
    RESULTS,
    TOURNAMENT,
    RegistrationService,
    ResultService,
    TournamentService,
    medals_by_year,
    registration_service,
    registration_warnings,
    result_service,
    summarize,
)
from app.modules.sport.service import FederationService, RankService, WeightCategoryService

web = APIRouter(include_in_schema=False)
api = APIRouter(tags=["competitions"])

TOURNAMENT_FIELDS = TournamentService.fields
UPCOMING_DAYS = 60
WEIGHT_WIDGET_DAYS = 30
WEIGHT_TONES = {
    "far": "badge-danger",
    "over": "badge-danger",
    "no_weight": "badge-warning",
    "no_limit": "badge-muted",
    "no_class": "badge-muted",
    "under": "badge-accent",
    "ok": "badge-success",
}


def _form_common(db: Session, ctx: ClubContext) -> dict[str, Any]:
    ranks = RankService(db, ctx).list(active_only=True)
    return {
        "disciplines": DisciplineService(db, ctx).list(active_only=True),
        "federations": FederationService(db, ctx).list(active_only=True),
        "levels": [x.value for x in TournamentLevel],
        "statuses": [s.value for s in RegistrationStatus],
        "places": PLACES,
        "medal_colors": MEDAL_COLORS,
        "ranks": ranks,
        "clubs": MemberClubService(db, ctx).visible(),
        "weight_classes": WeightCategoryService(db, ctx).names(),
    }


# ---- profile section ------------------------------------------------------------------


def profile_context(session: Session, ctx: ClubContext, athlete: Athlete) -> dict[str, Any]:
    results_svc = result_service(session, ctx)
    regs_svc = registration_service(session, ctx)
    tsvc = TournamentService(session, ctx, results_svc.perms)
    today = ctx.today()
    results = results_svc.for_athlete(athlete)
    regs = [r for r in regs_svc.for_athlete(athlete) if r.tournament.last_day >= today]
    regs.sort(key=lambda r: r.tournament.starts_on)
    can_see_tournaments = results_svc.perms.can_read(TOURNAMENT)
    standing = [
        r
        for r in regs
        if r.status != RegistrationStatus.WITHDRAWN.value
        and r.tournament.starts_on >= today
        and r.tournament.deleted_at is None
    ]
    over = (
        [c for c in weight.checks(session, ctx, standing, today) if c.over]
        if standing and results_svc.perms.can_read(WEIGHT)
        else []
    )
    return {
        "overweight": {c.registration.id: weight.fmt_kg(c.diff) for c in over},
        "results": results,
        "summary": summarize(results),
        "years": medals_by_year(results),
        "ages": {r.id: age_on(athlete.birth_date, r.event_date) for r in results},
        "registrations": regs,
        "warnings": {
            r.id: registration_warnings(session, ctx, results_svc.perms, athlete, r.tournament)
            for r in regs
            if r.status != RegistrationStatus.WITHDRAWN.value
        },
        "tournaments": tsvc.list() if can_see_tournaments else [],
        "upcoming": tsvc.list(upcoming=True) if can_see_tournaments else [],
        "show_tournament_links": can_see_tournaments,
        "decision": results_svc.decision("create").value,
        "edit_decision": results_svc.decision("update").value,
        **_form_common(session, ctx),
    }


def timeline(session: Session, ctx: ClubContext, athlete: Athlete, t: Any) -> list[TimelineEntry]:
    # Without a tournament that can be opened: the list of the results in the profile.
    results = None if in_cabinet(ctx) else f"/athletes/{athlete.id}#results"
    out = []
    for r in result_service(session, ctx).for_athlete(athlete):
        title = t.gettext(f"competitions.timeline.place_{r.place}", event=r.event_name)
        sub = " · ".join(
            x for x in (r.discipline.name if r.discipline else "", r.weight_class or "") if x
        )
        out.append(
            TimelineEntry(
                r.event_date,
                "result",
                title,
                sub,
                "trophy",
                MEDAL_COLORS.get(r.place, "muted"),
                tournament_href(session, ctx, athlete, r.tournament) or results,
            )
        )
    return out


# ---- tournaments: web -----------------------------------------------------------------


def _tournaments_page(
    page: Any,
    db: Session,
    ctx: ClubContext,
    perms: Any,
    errors: dict[str, str],
    v: dict[str, Any],
) -> Response:
    svc = TournamentService(db, ctx, perms)
    today = ctx.today()
    upcoming = svc.list(upcoming=True, today=today)
    past = svc.list(upcoming=False, today=today)
    common = _form_common(db, ctx)
    db.commit()
    return page.render(
        "competitions/tournaments.html",
        status_code=422 if errors else 200,
        upcoming=upcoming,
        past=past,
        counts=svc.registration_counts([t.id for t in upcoming + past]),
        can_write=svc.can_write(),
        can_show=svc.can_show(),
        today=today,
        errors=errors,
        v=v,
        **common,
    )


@web.get("/tournaments")
def tournaments_page(page: PageDep, db: DbSession, ctx: ClubCtx, perms: Perms) -> Response:
    perms.require(f"{TOURNAMENT}.read")
    return _tournaments_page(page, db, ctx, perms, {}, {})


@web.post("/tournaments")
async def tournament_create(
    request: Request, page: PageDep, db: DbSession, ctx: ClubCtx, perms: Perms
) -> Response:
    raw = {k: (await request.form()).get(k) for k in TOURNAMENT_FIELDS}
    try:
        t = TournamentService(db, ctx, perms).create(raw)
    except ValidationFailed as exc:
        db.rollback()
        return _tournaments_page(page, db, ctx, perms, exc.errors, raw)
    db.commit()
    return redirect(
        f"/tournaments/{t.id}", flash=("success", "competitions.flash.tournament_saved")
    )


def _sections(db: Session, ctx: ClubContext, perms: Any, t: Tournament) -> list[Any]:
    access = ModuleAccess(db, ctx.club_id)
    out = [
        (item, item.context(db, ctx, t))
        for module, item in registry.extensions(TOURNAMENT_SECTION)
        if isinstance(item, TournamentSection)
        and access.is_enabled(module, ctx.actor.role)
        and not module_hidden(db, ctx.actor, module)  # hidden by the administrator
        and perms.can_read(item.resource)
    ]
    return sorted(out, key=lambda x: x[0].order)


def _weight_control(
    db: Session, ctx: ClubContext, perms: Any, t: Tournament, regs: list[Registration], today: date
) -> dict[str, Any] | None:
    """The weight control card: shown until the tournament starts, to those who may see
    athletes' weights."""
    standing = [r for r in regs if r.status != RegistrationStatus.WITHDRAWN.value]
    if t.starts_on < today or not standing or not perms.can_read(WEIGHT):
        return None
    rows = weight.by_urgency(weight.checks(db, ctx, standing, today))
    return {
        "rows": rows,
        "days": (t.starts_on - today).days,
        "over": sum(1 for c in rows if c.over),
        "unweighed": len({c.athlete.id for c in rows if c.needs_weighing}),
        "unknown": any(c.state == "no_limit" for c in rows),
        "decision": perms.decision(f"{WEIGHT}.create").value,
        "stale_days": weight.STALE_DAYS,
        "tones": WEIGHT_TONES,
    }


def _detail_page(
    page: Any, db: Session, ctx: ClubContext, perms: Any, t: Tournament, errors: dict[str, str]
) -> Response:
    svc = TournamentService(db, ctx, perms)
    regs = svc.registrations(t)
    results = svc.results(t)
    reg_svc = registration_service(db, ctx)
    res_svc = result_service(db, ctx)
    show_results = perms.can_read(RESULTS)
    registered = {r.athlete_id for r in regs if r.status != RegistrationStatus.WITHDRAWN.value}
    candidates = (
        list(
            svc.athletes.list(
                svc.athletes.query()
                .where(Athlete.status == AthleteStatus.ACTIVE.value)
                .order_by(Athlete.sort_name)
            )
        )
        if show_results
        else []
    )
    today = ctx.today()
    asked_svc = StaffRequests(db, ctx, perms)
    asked = asked_svc.waiting(tournament_id=t.id)
    common = _form_common(db, ctx)
    sections = _sections(db, ctx, perms, t)
    weight_control = _weight_control(db, ctx, perms, t, regs, today) if show_results else None
    db.commit()
    return page.render(
        "competitions/tournament.html",
        status_code=422 if errors else 200,
        t=t,
        sections=sections,
        asked=asked,
        asked_warnings={
            w.request.id: registration_warnings(db, ctx, perms, w.athlete, t) for w in asked
        },
        can_enter=asked_svc.can_enter(),
        note_max=NOTE_MAX,
        weight=weight_control,
        kg=weight.fmt_kg,
        regs=regs if show_results else [],
        results=results if show_results else [],
        summary=summarize(results),
        warnings={
            r.id: registration_warnings(db, ctx, perms, r.athlete, t)
            for r in regs
            if r.status != RegistrationStatus.WITHDRAWN.value
        }
        if show_results
        else {},
        ages={r.id: age_on(r.athlete.birth_date, r.event_date) for r in results},
        candidates=[a for a in candidates if a.id not in registered],
        registered_athletes=[r.athlete for r in regs if r.status != "withdrawn"],
        show_results=show_results,
        can_write=svc.can_write(),
        reg_decision=reg_svc.decision("create").value,
        reg_edit_decision=reg_svc.decision("update").value,
        res_decision=res_svc.decision("create").value,
        is_past=t.starts_on <= today,
        unseen=t.hidden and t.last_day >= today,
        can_show=svc.can_show(),
        today=today,
        errors=errors,
        v={},
        **common,
    )


@web.get("/tournaments/{tournament_id}")
def tournament_page(
    tournament_id: str, page: PageDep, db: DbSession, ctx: ClubCtx, perms: Perms
) -> Response:
    perms.require(f"{TOURNAMENT}.read")
    t = TournamentService(db, ctx, perms).get(tournament_id)
    return _detail_page(page, db, ctx, perms, t, {})


@web.post("/tournaments/{tournament_id}")
async def tournament_update(
    tournament_id: str, request: Request, page: PageDep, db: DbSession, ctx: ClubCtx, perms: Perms
) -> Response:
    svc = TournamentService(db, ctx, perms)
    t = svc.get(tournament_id)
    form = await request.form()
    try:
        svc.update(t, {k: form.get(k) for k in TOURNAMENT_FIELDS})
    except ValidationFailed as exc:
        db.rollback()
        return _detail_page(page, db, ctx, perms, svc.get(tournament_id), exc.errors)
    db.commit()
    return redirect(
        f"/tournaments/{t.id}", flash=("success", "competitions.flash.tournament_saved")
    )


@web.post("/tournaments/{tournament_id}/show")
def tournament_show(
    tournament_id: str, db: DbSession, ctx: ClubCtx, perms: Perms, back: str = ""
) -> Response:
    """One tap: the personal cabinets show the tournament from now on."""
    svc = TournamentService(db, ctx, perms)
    t = svc.get(tournament_id)
    svc.show(t)
    db.commit()
    url = "/tournaments" if back == "list" else f"/tournaments/{t.id}"
    return redirect(url, flash=("success", "competitions.flash.shown"))


@web.post("/tournaments/{tournament_id}/delete")
def tournament_delete(
    tournament_id: str, _admin: AdminActor, db: DbSession, ctx: ClubCtx, perms: Perms
) -> Response:
    svc = TournamentService(db, ctx, perms)
    svc.delete(svc.get(tournament_id))
    db.commit()
    return redirect("/tournaments", flash=("success", "competitions.flash.tournament_deleted"))


@web.post("/tournaments/{tournament_id}/register")
async def tournament_register(
    tournament_id: str, request: Request, db: DbSession, ctx: ClubCtx, perms: Perms
) -> Response:
    """Register several athletes at once (one registration per athlete)."""
    t = TournamentService(db, ctx, perms).get(tournament_id)
    form = form_values(await request.form())
    ids = form.pop("athlete_ids", [])
    ids = [ids] if isinstance(ids, str) else list(ids)
    back = f"/tournaments/{t.id}#registrations"
    if not ids:
        return redirect(back, flash=("error", "competitions.error.no_athletes"))
    svc = registration_service(db, ctx)
    proposed = False
    try:
        for athlete_id in ids:
            saved = svc.create(svc.athlete(athlete_id), {**form, "tournament_id": t.id})
            proposed = proposed or saved.proposed
    except ValidationFailed as exc:
        db.rollback()
        return redirect(back, flash=("error", next(iter(exc.errors.values()))))
    db.commit()
    if proposed:
        return redirect(back, flash=("info", "athletes.flash.proposed"))
    return redirect(back, flash=("success", "competitions.flash.registered"))


@web.post("/tournaments/{tournament_id}/registrations/{registration_id}/status")
async def registration_status(
    tournament_id: str,
    registration_id: str,
    request: Request,
    db: DbSession,
    ctx: ClubCtx,
) -> Response:
    svc = registration_service(db, ctx)
    reg = svc.get(registration_id)
    back = f"/tournaments/{tournament_id}#registrations"
    raw = {**svc.snapshot(reg), "status": (await request.form()).get("status")}
    try:
        saved = svc.update(reg, raw)
    except ValidationFailed as exc:
        db.rollback()
        return redirect(back, flash=("error", next(iter(exc.errors.values()))))
    db.commit()
    if saved.proposed:
        return redirect(back, flash=("info", "athletes.flash.proposed"))
    return redirect(back, flash=("success", "competitions.flash.registered"))


@web.post("/tournaments/{tournament_id}/weigh")
async def tournament_weigh(
    tournament_id: str,
    request: Request,
    db: DbSession,
    ctx: ClubCtx,
    perms: Perms,
    storage: StorageDep,
) -> Response:
    """Today's weigh-in of an entered athlete, straight from the weight control card."""
    perms.require(f"{TOURNAMENT}.read")
    perms.require(f"{RESULTS}.read")
    svc = TournamentService(db, ctx, perms)
    t = svc.get(tournament_id)
    form = await request.form()
    athlete_id = str(form.get("athlete_id") or "")
    reg = next(
        (
            r
            for r in svc.registrations(t)
            if r.athlete_id == athlete_id and r.status != RegistrationStatus.WITHDRAWN.value
        ),
        None,
    )
    if reg is None:
        raise NotFound(f"Registration of {athlete_id}")
    back = f"/tournaments/{t.id}#weight"
    try:
        out = AthleteService(db, ctx, perms, storage).add_weight(
            reg.athlete, None, form.get("weight_kg"), None
        )
    except ValidationFailed as exc:
        db.rollback()
        return redirect(back, flash=("error", next(iter(exc.errors.values()))))
    db.commit()
    proposed = not hasattr(out, "weight_kg")
    flash = (
        ("info", "athletes.flash.proposed") if proposed else ("success", "athletes.flash.weight")
    )
    return redirect(back, flash=flash)


@web.post("/tournaments/{tournament_id}/results")
async def tournament_result(
    tournament_id: str, request: Request, db: DbSession, ctx: ClubCtx, perms: Perms
) -> Response:
    t = TournamentService(db, ctx, perms).get(tournament_id)
    form = form_values(await request.form())
    back = f"/tournaments/{t.id}#results"
    svc = result_service(db, ctx)
    athlete_id = str(form.pop("athlete_id", "") or "")
    if not athlete_id:
        return redirect(back, flash=("error", "competitions.error.no_athletes"))
    try:
        saved = svc.create(svc.athlete(athlete_id), {**form, "tournament_id": t.id})
    except ValidationFailed as exc:
        db.rollback()
        return redirect(back, flash=("error", next(iter(exc.errors.values()))))
    db.commit()
    if saved.proposed:
        return redirect(back, flash=("info", "athletes.flash.proposed"))
    return redirect(back, flash=("success", "competitions.flash.saved"))


# ---- results overview -----------------------------------------------------------------


@web.get("/results")
def results_page(
    page: PageDep,
    db: DbSession,
    ctx: ClubCtx,
    perms: Perms,
    year: str = "",
    discipline: str = "",
    place: str = "",
    number: Annotated[str, Query(alias="page")] = "",
) -> Response:
    perms.require(f"{RESULTS}.read")
    svc = result_service(db, ctx)
    all_results = list(db.scalars(svc.visible()))
    years = sorted({r.event_date.year for r in all_results}, reverse=True)
    stmt = svc.visible()
    if year.isdigit():
        stmt = stmt.where(extract("year", Result.event_date) == int(year))
    if discipline:
        stmt = stmt.where(Result.discipline_id == discipline)
    if place == "medal":
        stmt = stmt.where(Result.place.in_((1, 2, 3)))
    elif place in PLACES:
        stmt = stmt.where(Result.place == int(place))
    results = list(db.scalars(stmt.order_by(Result.event_date.desc(), Result.place, Result.id)))
    chosen = {"year": year, "discipline": discipline, "place": place}
    pager = paginate(results, number, "/results", chosen)
    common = _form_common(db, ctx)
    db.commit()
    return page.render(
        "competitions/results.html",
        results=pager.rows,
        pager=pager,
        summary=summarize(results),
        chart=medals_by_year(all_results),
        ages={r.id: age_on(r.athlete.birth_date, r.event_date) for r in pager.rows},
        years=years,
        f=chosen,
        **common,
    )


# ---- dashboard widget -----------------------------------------------------------------


def upcoming_widget(db: Session, ctx: ClubContext) -> dict[str, Any]:
    perms_svc = TournamentService(db, ctx)
    today = ctx.today()
    horizon = today + timedelta(days=UPCOMING_DAYS)
    items = [t for t in perms_svc.list(upcoming=True, today=today) if t.starts_on <= horizon]
    counts = perms_svc.registration_counts([t.id for t in items])
    return {
        "tournaments": [
            {"t": t, "n": counts.get(t.id, 0), "days": (t.starts_on - today).days}
            for t in items[:6]
        ],
        "more": max(0, len(items) - 6),
        "days": UPCOMING_DAYS,
    }


def weight_widget(db: Session, ctx: ClubContext) -> dict[str, Any]:
    """Athletes above the limit of their class at tournaments of the next weeks. Off the
    dashboard when there is nothing to do or the user may not see weights."""
    svc = TournamentService(db, ctx)
    if not (svc.perms.can_read(RESULTS) and svc.perms.can_read(WEIGHT)):
        return {}
    today = ctx.today()
    horizon = today + timedelta(days=WEIGHT_WIDGET_DAYS)
    soon = [t for t in svc.list(upcoming=True, today=today) if today <= t.starts_on <= horizon]
    regs = svc.active_registrations([t.id for t in soon])
    regs.sort(key=lambda r: (r.tournament.starts_on, r.athlete.sort_name))
    rows = weight.checks(db, ctx, regs, today)
    over = sorted(
        (c for c in rows if c.over),
        key=lambda c: (c.registration.tournament.starts_on, -(c.diff or 0)),
    )
    unweighed = [c for c in rows if c.needs_weighing]
    if not over and not unweighed:
        return {}
    links = svc.perms.can_read(TOURNAMENT)  # the tournament page needs its own access
    return {
        "links": links,
        "over": over,
        "rows": over[:6],
        "more": max(0, len(over) - 6),
        "left": {
            c.registration.id: (c.registration.tournament.starts_on - today).days for c in over
        },
        "unweighed": len({c.athlete.id for c in unweighed}),
        "weigh_at": unweighed[0].registration.tournament_id if unweighed and links else None,
        "days": WEIGHT_WIDGET_DAYS,
        "kg": weight.fmt_kg,
    }


HOME_DAYS = 7


def home_tournaments(db: Session, ctx: ClubContext) -> list[tuple[str, str | None]]:
    """Tournaments under way or starting within a week (home page)."""
    today = ctx.today()
    return [
        (t.name, f"/tournaments/{t.id}")
        for t in TournamentService(db, ctx).list(upcoming=True, today=today)
        if t.starts_on <= today + timedelta(days=HOME_DAYS)
    ]


def home_overweight(db: Session, ctx: ClubContext) -> list[tuple[str, str | None]]:
    """Entered athletes above the limit of their class, each once (the nearest
    tournament), for the tournaments the weight widget covers (home page)."""
    data = weight_widget(db, ctx)
    if not data:
        return []
    kg = data["kg"]
    profiles = TournamentService(db, ctx).perms.can_read(CORE)
    people: dict[str, tuple[str, str | None]] = {}
    for c in data["over"]:  # the nearest tournament first
        if data["links"]:
            link: str | None = f"/tournaments/{c.registration.tournament_id}#weight"
        else:
            link = f"/athletes/{c.athlete.id}?tab=sport#weight" if profiles else None
        people.setdefault(c.athlete.id, (f"{c.athlete.short_name} (+{kg(c.diff)})", link))
    return list(people.values())


# ---- API: tournaments -----------------------------------------------------------------


def _tournament_out(t: Tournament, n: int = 0) -> TournamentOut:
    return TournamentOut(
        id=t.id,
        name=t.name,
        starts_on=t.starts_on,
        ends_on=t.ends_on,
        location=t.location,
        organizer=t.organizer,
        federation_id=t.federation_id,
        level=t.level,
        registration_deadline=t.registration_deadline,
        url=t.url,
        notes=t.notes,
        member_club_id=t.member_club_id,
        hidden=t.hidden,
        registrations=n,
    )


@api.get("/tournaments", response_model=list[TournamentOut])
def api_tournaments(
    db: DbSession, ctx: ClubCtx, perms: Perms, upcoming: bool | None = None
) -> list[TournamentOut]:
    perms.require(f"{TOURNAMENT}.read")
    svc = TournamentService(db, ctx, perms)
    items = svc.list(upcoming=upcoming)
    counts = svc.registration_counts([t.id for t in items])
    return [_tournament_out(t, counts.get(t.id, 0)) for t in items]


@api.post("/tournaments", response_model=TournamentOut, status_code=201)
def api_tournament_create(
    body: TournamentIn, db: DbSession, ctx: ClubCtx, perms: Perms
) -> TournamentOut:
    t = TournamentService(db, ctx, perms).create(body.model_dump())
    db.commit()
    return _tournament_out(t)


@api.get("/tournaments/{tournament_id}", response_model=TournamentOut)
def api_tournament(tournament_id: str, db: DbSession, ctx: ClubCtx, perms: Perms) -> TournamentOut:
    perms.require(f"{TOURNAMENT}.read")
    svc = TournamentService(db, ctx, perms)
    t = svc.get(tournament_id)
    return _tournament_out(t, svc.registration_counts([t.id]).get(t.id, 0))


@api.patch("/tournaments/{tournament_id}", response_model=TournamentOut)
def api_tournament_update(
    tournament_id: str, body: TournamentIn, db: DbSession, ctx: ClubCtx, perms: Perms
) -> TournamentOut:
    svc = TournamentService(db, ctx, perms)
    t = svc.get(tournament_id)
    patch = body.model_dump(exclude_unset=True)
    current = {k: getattr(t, k) for k in TOURNAMENT_FIELDS}
    svc.update(
        t, {**{k: v.isoformat() if isinstance(v, date) else v for k, v in current.items()}, **patch}
    )
    db.commit()
    return _tournament_out(t)


@api.delete("/tournaments/{tournament_id}", status_code=204)
def api_tournament_delete(
    tournament_id: str, _admin: AdminActor, db: DbSession, ctx: ClubCtx, perms: Perms
) -> Response:
    svc = TournamentService(db, ctx, perms)
    svc.delete(svc.get(tournament_id))
    db.commit()
    return Response(status_code=204)


@api.get("/tournaments/{tournament_id}/registrations", response_model=list[RegistrationOut])
def api_tournament_registrations(
    tournament_id: str, db: DbSession, ctx: ClubCtx, perms: Perms
) -> list[RegistrationOut]:
    perms.require(f"{TOURNAMENT}.read")
    perms.require(f"{RESULTS}.read")
    svc = TournamentService(db, ctx, perms)
    t = svc.get(tournament_id)
    out = []
    for r in svc.registrations(t):
        data = _registration_out(r)
        if r.status != RegistrationStatus.WITHDRAWN.value:
            data["warnings"] = registration_warnings(db, ctx, perms, r.athlete, t)
        out.append(RegistrationOut(**data))
    return out


@api.get("/tournaments/{tournament_id}/weight-control", response_model=list[WeightCheckOut])
def api_weight_control(
    tournament_id: str, db: DbSession, ctx: ClubCtx, perms: Perms
) -> list[WeightCheckOut]:
    """Latest weigh-in of every entered athlete against the limit of their weight class,
    the most urgent first."""
    perms.require(f"{TOURNAMENT}.read")
    perms.require(f"{RESULTS}.read")
    perms.require(f"{WEIGHT}.read")
    svc = TournamentService(db, ctx, perms)
    t = svc.get(tournament_id)
    today = ctx.today()
    standing = [r for r in svc.registrations(t) if r.status != RegistrationStatus.WITHDRAWN.value]
    return [
        WeightCheckOut(
            registration_id=c.registration.id,
            athlete_id=c.athlete.id,
            athlete_name=c.athlete.full_name,
            weight_class=c.registration.weight_class,
            limit_min_kg=c.limit.min_kg if c.limit else None,
            limit_max_kg=c.limit.max_kg if c.limit else None,
            weight_kg=c.weight_kg,
            measured_on=c.measured_on,
            diff_kg=c.diff,
            state=c.state,
            stale=c.stale,
            days_left=(t.starts_on - today).days,
        )
        for c in weight.by_urgency(weight.checks(db, ctx, standing, today))
    ]


@api.get("/tournaments/{tournament_id}/results", response_model=list[ResultOut])
def api_tournament_results(
    tournament_id: str, db: DbSession, ctx: ClubCtx, perms: Perms
) -> list[ResultOut]:
    perms.require(f"{TOURNAMENT}.read")
    perms.require(f"{RESULTS}.read")
    svc = TournamentService(db, ctx, perms)
    return [ResultOut(**_result_out(r)) for r in svc.results(svc.get(tournament_id))]


# ---- API + web: athlete records -------------------------------------------------------


def _registration_out(r: Registration) -> dict[str, Any]:
    return {
        "id": r.id,
        "athlete_id": r.athlete_id,
        "tournament_id": r.tournament_id,
        "tournament": r.tournament.name,
        "starts_on": r.tournament.starts_on,
        "discipline_id": r.discipline_id,
        "weight_class": r.weight_class,
        "age_category": r.age_category,
        "status": r.status,
        "notes": r.notes,
    }


def _result_out(r: Result) -> dict[str, Any]:
    return {
        "id": r.id,
        "athlete_id": r.athlete_id,
        "tournament_id": r.tournament_id,
        "event_name": r.event_name,
        "event_date": r.event_date,
        "location": r.location,
        "discipline_id": r.discipline_id,
        "weight_class": r.weight_class,
        "age_category": r.age_category,
        "rank_id": r.rank_id,
        "place": r.place,
        "fights": r.fights,
        "wins": r.wins,
        "losses": r.losses,
        "wins_submission": r.wins_submission,
        "wins_points": r.wins_points,
        "wins_ko": r.wins_ko,
        "age_at_event": age_on(r.athlete.birth_date, r.event_date) if r.athlete else None,
        "notes": r.notes,
    }


def _results(session: Session, ctx: ClubContext) -> ResultService:
    return result_service(session, ctx)


def _registrations(session: Session, ctx: ClubContext) -> RegistrationService:
    return registration_service(session, ctx)


mount_record_routes(
    web,
    api,
    path="results",
    factory=_results,
    anchor="results",
    flash_prefix="competitions",
    schema_in=ResultIn,
    schema_out=ResultOut,
    out=lambda r, _today: _result_out(r),
    tag="competitions",
)
mount_record_routes(
    web,
    api,
    path="registrations",
    factory=_registrations,
    anchor="registrations",
    flash_prefix="competitions",
    schema_in=RegistrationIn,
    schema_out=RegistrationOut,
    out=lambda r, _today: _registration_out(r),
    tag="competitions",
)

__all__ = ["api", "profile_context", "timeline", "upcoming_widget", "web"]
