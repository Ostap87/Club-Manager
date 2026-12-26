"""Tournament pages, results overview, athlete profile section, timeline and API."""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import replace
from datetime import date, timedelta
from typing import Any
from urllib.parse import urlencode

from fastapi import Request
from fastapi.responses import Response
from sqlalchemy import and_, extract
from sqlalchemy.orm import Session

from app.core.auth.deps import AdminActor, ClubCtx, DbSession, Perms
from app.core.context import ClubContext
from app.core.errors import ValidationFailed
from app.core.filters import (
    MAX_QUERY,
    QUICK,
    Field,
    FilterBar,
    Option,
    Params,
    multi_params,
)
from app.core.i18n import Translator
from app.core.modules.registry import ModuleAccess, registry
from app.core.names import sort_key
from app.core.search import matches, words
from app.core.storage import StorageDep
from app.core.tenancy import NotFound
from app.core.ui import module_hidden
from app.core.web.release import APIRouter
from app.core.web.templating import PageDep, redirect
from app.modules.athletes.disciplines import expand_ids
from app.modules.athletes.domain import age_on
from app.modules.athletes.extensions import TimelineEntry, in_cabinet
from app.modules.athletes.filters import PeopleBar, club_field, people_bar
from app.modules.athletes.models import Athlete, AthleteStatus
from app.modules.athletes.record_routes import form_values, mount_record_routes
from app.modules.athletes.records import fmt_date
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
    entries = [(athlete, r.tournament) for r in regs]
    warned = registration_warnings(session, ctx, results_svc.perms, entries)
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
            r.id: warned.get((athlete.id, r.tournament_id), [])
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
                None if in_cabinet(ctx) else tournament_href(r.tournament),
                TOURNAMENT,
            )
        )
    return out


# ---- tournaments: web -----------------------------------------------------------------


def _tournaments_bar(page: Any, every: Sequence[Tournament]) -> FilterBar:
    t = page.t
    years = sorted({x.starts_on.year for x in every}, reverse=True)
    names = {x.federation.id: x.federation.name for x in every if x.federation is not None}
    fields = []
    if years:
        options = tuple(Option(str(y), str(y)) for y in years)
        label = t.gettext("competitions.results.year")
        fields = [Field("year", label, "choice", options, place=QUICK), _level_field(t, QUICK)]
    if names:
        chosen = sorted(names.items(), key=lambda item: sort_key(item[1]))
        options = tuple(Option(k, name) for k, name in chosen)
        label = t.gettext("competitions.tfield.federation_id")
        fields.append(Field("federation", label, "choice", options))
    return FilterBar(
        "tournaments",
        "/tournaments",
        fields,
        multi_params(page.request.query_params.multi_items()),
        t,
        t.gettext("competitions.tournaments.search"),
    )


def _tournaments_found(bar: FilterBar, every: Sequence[Tournament]) -> list[Tournament]:
    year, level, federation = (bar.one(k) for k in ("year", "level", "federation"))
    terms = words(bar.q)
    return [
        t
        for t in every
        if (not bar.q or (terms and matches(terms, t.name, t.location)))
        and (not year or t.starts_on.year == int(year))
        and (not level or t.level == level)
        and (not federation or t.federation_id == federation)
    ]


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
    every = [*upcoming, *past]
    bar = _tournaments_bar(page, every)
    found = {t.id for t in _tournaments_found(bar, every)}
    pager = bar.paginate([t for t in past if t.id in found])
    first = pager.page == 1
    soon = [t for t in upcoming if t.id in found and first]
    common = _form_common(db, ctx)
    db.commit()
    return page.render(
        "competitions/tournaments.html",
        status_code=422 if errors else 200,
        bar=bar,
        total=len(found),
        nothing_yet=not every,
        unseen=[t for t in upcoming if t.hidden],
        upcoming=soon,
        with_upcoming=first,
        past=pager.rows,
        pager=pager,
        counts=svc.registration_counts([t.id for t in (*soon, *pager.rows)]),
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


def _of_people[T: (Registration, Result)](
    db: Session, people: PeopleBar, rows: Sequence[T]
) -> list[T]:
    """The rows of the athletes the search and the club leave."""
    chosen, club = people.ids, people.bar.one("club")
    ids = set(db.scalars(chosen)) if chosen is not None else None
    return [
        r
        for r in rows
        if (ids is None or r.athlete_id in ids) and (not club or r.athlete.member_club_id == club)
    ]


def _back(t: str, form: Any, anchor: str) -> str:
    """The page of the tournament as it was filtered when the form was sent."""
    kept = [(k, str(form.get(f"back.{k}") or "")[:MAX_QUERY]) for k in ("q", "club")]
    query = urlencode([(k, v) for k, v in kept if v])
    return f"/tournaments/{t}{'?' if query else ''}{query}#{anchor}"


def _detail_page(
    page: Any, db: Session, ctx: ClubContext, perms: Any, t: Tournament, errors: dict[str, str]
) -> Response:
    svc = TournamentService(db, ctx, perms)
    all_regs = svc.registrations(t)
    all_results = svc.results(t)
    people = people_bar(
        db,
        ctx,
        perms,
        page.t,
        page.request,
        "tournament",
        f"/tournaments/{t.id}",
        club_field(
            MemberClubService(db, ctx).visible(),
            page.t,
            multi_params(page.request.query_params.multi_items()),
        )
        if perms.can_read(CORE)
        else [],
        filters_of_people=False,
    )
    bar = people.bar
    regs, results = _of_people(db, people, all_regs), _of_people(db, people, all_results)
    reg_svc = registration_service(db, ctx)
    res_svc = result_service(db, ctx)
    show_results = perms.can_read(RESULTS)
    standing = [r for r in all_regs if r.status != RegistrationStatus.WITHDRAWN.value]
    registered = {r.athlete_id for r in standing}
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
    entered = [r.athlete for r in standing] if show_results else []
    entries = [(a, t) for a in (*entered, *(w.athlete for w in asked))]
    warned = registration_warnings(db, ctx, perms, entries)
    db.commit()
    return page.render(
        "competitions/tournament.html",
        status_code=422 if errors else 200,
        t=t,
        sections=sections,
        asked=asked,
        can_enter=asked_svc.can_enter(),
        note_max=NOTE_MAX,
        weight=weight_control,
        kg=weight.fmt_kg,
        regs=regs if show_results else [],
        results=results if show_results else [],
        summary=summarize(results),
        warnings={athlete_id: found for (athlete_id, _t), found in warned.items()},
        ages={r.id: age_on(r.athlete.birth_date, r.event_date) for r in results},
        candidates=[a for a in candidates if a.id not in registered],
        registered_athletes=entered,
        shown_athletes=[r.athlete for r in regs if r.status != "withdrawn"],
        bar=bar,
        with_bar=show_results and bool(all_regs or all_results),
        total=len({r.athlete_id for r in (*regs, *results)}),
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
    form = await request.form()
    back = _back(tournament_id, form, "registrations")
    raw = {**svc.snapshot(reg), "status": form.get("status")}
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
    back = _back(t.id, form, "weight")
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
    back = _back(t.id, form, "tournament-results")
    form = {k: v for k, v in form.items() if not k.startswith("back.")}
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


def _result_fields(
    db: Session, ctx: ClubContext, svc: ResultService, t: Translator, params: Params
) -> list[Field]:
    every = t.gettext("filter.any")
    years = tuple(Option(str(y), str(y)) for y in svc.years())
    disciplines = tuple(
        Option(d.id, d.name) for d in DisciplineService(db, ctx).list(active_only=True)
    )
    places = (
        Option("medal", t.gettext("competitions.filter.any_medal")),
        *(Option(p, t.gettext(f"competitions.place.{p}")) for p in PLACES),
    )
    label = t.gettext("competitions.field.discipline_id")
    out = []
    if years:
        name = t.gettext("competitions.results.year")
        out.append(Field("year", name, "choice", years, place=QUICK, everything=every))
    if disciplines:
        out.append(Field("discipline", label, "choice", disciplines, place=QUICK))
    out.append(Field("place", t.gettext("competitions.field.place"), "choice", places))
    if svc.perms.can_read(TOURNAMENT):
        held = tuple(Option(x.id, f"{x.name}, {fmt_date(x.starts_on)}") for x in svc.tournaments())
        if held:
            out.append(_level_field(t))
            name = t.gettext("competitions.field.tournament_id")
            out.append(Field("tournament", name, "choice", held))
    if svc.perms.can_read(CORE):  # the list itself does not say whose club it is
        clubs = MemberClubService(db, ctx).visible()
        out += [replace(f, place="person") for f in club_field(clubs, t, params)]
    return out


def _level_field(t: Translator, place: str = "other") -> Field:
    options = tuple(Option(x.value, t.gettext(f"competitions.level.{x}")) for x in TournamentLevel)
    return Field("level", t.gettext("competitions.tfield.level"), "choice", options, place=place)


@web.get("/results")
def results_page(page: PageDep, db: DbSession, ctx: ClubCtx, perms: Perms) -> Response:
    perms.require(f"{RESULTS}.read")
    svc = result_service(db, ctx)
    params = multi_params(page.request.query_params.multi_items())
    people = people_bar(
        db,
        ctx,
        perms,
        page.t,
        page.request,
        "results",
        "/results",
        _result_fields(db, ctx, svc, page.t, params),
        skip=("discipline",),  # that of the result is here
    )
    bar = people.bar
    stmt = svc.visible()
    if (ids := people.ids) is not None:
        stmt = stmt.where(Result.athlete_id.in_(ids))
    if club := bar.one("club"):
        stmt = stmt.where(Result.athlete.has(Athlete.member_club_id == club))
    if discipline := bar.one("discipline"):
        stmt = stmt.where(Result.discipline_id.in_(expand_ids(db, ctx, [discipline])))
    place = bar.one("place")
    if place == "medal":
        stmt = stmt.where(Result.place.in_((1, 2, 3)))
    elif place:
        stmt = stmt.where(Result.place == int(place))
    if tournament := bar.one("tournament"):
        stmt = stmt.where(Result.tournament_id == tournament)
    if level := bar.one("level"):
        stmt = stmt.where(
            Result.tournament.has(and_(Tournament.level == level, Tournament.deleted_at.is_(None)))
        )
    chart = svc.medals(stmt)  # of every year: it compares them
    if year := bar.one("year"):
        stmt = stmt.where(extract("year", Result.event_date) == int(year))
    order = (Result.event_date.desc(), Result.place, Result.id)
    pager = people.paginate(list(db.scalars(stmt.with_only_columns(Result.id).order_by(*order))))
    results = svc.load(pager.rows)
    summary = svc.summary(stmt)
    db.commit()
    return page.render(
        "competitions/results.html",
        results=results,
        pager=pager,
        bar=bar,
        total=pager.total,
        summary=summary,
        chart=chart,
        ages={r.id: age_on(r.athlete.birth_date, r.event_date) for r in results},
    )


# ---- dashboard widget -----------------------------------------------------------------


def _count(counts: dict[str, int] | None, t: Tournament) -> int | None:
    return None if counts is None else counts.get(t.id, 0)


def upcoming_widget(db: Session, ctx: ClubContext) -> dict[str, Any]:
    perms_svc = TournamentService(db, ctx)
    today = ctx.today()
    horizon = today + timedelta(days=UPCOMING_DAYS)
    items = [t for t in perms_svc.list(upcoming=True, today=today) if t.starts_on <= horizon]
    counts = perms_svc.registration_counts([t.id for t in items])
    return {
        "tournaments": [
            {"t": t, "n": _count(counts, t), "days": (t.starts_on - today).days} for t in items[:6]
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


def _tournament_out(t: Tournament, n: int | None = 0) -> TournamentOut:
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
    return [_tournament_out(t, _count(counts, t)) for t in items]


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
    return _tournament_out(t, _count(svc.registration_counts([t.id]), t))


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
    regs = svc.registrations(t)
    warned = registration_warnings(db, ctx, perms, [(r.athlete, t) for r in regs])
    out = []
    for r in regs:
        data = _registration_out(r)
        if r.status != RegistrationStatus.WITHDRAWN.value:
            data["warnings"] = [w.key for w in warned.get((r.athlete_id, t.id), [])]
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
