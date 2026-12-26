"""Team pages, CSV export, print sheet, dashboard widget, athlete profile section and API."""

from __future__ import annotations

from typing import Any

from fastapi import Request
from fastapi.responses import JSONResponse, Response
from sqlalchemy.orm import Session

from app.core.auth.confirm import Confirmed
from app.core.auth.deps import AdminActor, ClubCtx, DbSession, Perms, SettingsDep
from app.core.config import get_settings
from app.core.context import ClubContext
from app.core.errors import ValidationFailed
from app.core.filters import QUICK, Field, FilterBar, Option, Params, multi_params
from app.core.i18n import Translator, get_translator
from app.core.rbac.service import PermissionService
from app.core.reports import to_cell
from app.core.web.release import APIRouter
from app.core.web.templating import Page, PageDep, redirect
from app.modules.athletes.filters import club_field
from app.modules.athletes.flags import athlete_flags
from app.modules.athletes.models import Athlete
from app.modules.athletes.record_routes import form_values
from app.modules.athletes.service import AgeGroupService
from app.modules.teams import output
from app.modules.teams.models import (
    LegKind,
    MemberRole,
    MemberStatus,
    StaffRole,
    Team,
    TeamLeg,
    TeamMember,
    TeamStaff,
    TeamStatus,
    Transport,
)
from app.modules.teams.schemas import (
    LegIn,
    LegOut,
    LegPatch,
    MemberIn,
    MemberOut,
    MembersIn,
    RosterOut,
    StaffIn,
    StaffOut,
    StaffPatch,
    TeamDetailOut,
    TeamIn,
    TeamOut,
    TeamProposalOut,
)
from app.modules.teams.service import PICKER_ROWS, TEAM, TEAM_FIELDS, Saved, TeamService

web = APIRouter(include_in_schema=False)
api = APIRouter(tags=["teams"])

CSV_TYPE = "text/csv; charset=utf-8"
MEMBER_FORM_FIELDS = frozenset(
    {"role", "status", "discipline_id", "weight_class", "age_category", "notes"}
)


def _svc(db: Session, ctx: ClubContext, perms: PermissionService, t: Translator) -> TeamService:
    return TeamService(db, ctx, perms, t)


def _common(svc: TeamService) -> dict[str, Any]:
    return {
        "statuses": [s.value for s in TeamStatus],
        "member_roles": [r.value for r in MemberRole],
        "member_statuses": [s.value for s in MemberStatus],
        "staff_roles": [r.value for r in StaffRole],
        "leg_kinds": [k.value for k in LegKind],
        "transports": [x.value for x in Transport],
        "member_clubs": svc.owner_clubs(),
        "disciplines": svc.disciplines(),
        "picker_rows": PICKER_ROWS,
        "age_groups": AgeGroupService(svc.session, svc.ctx).groups(),
        "can_write": svc.can_write(),
        "can_edit": svc.can_edit(),
        "can_export": svc.can_export(),
        "is_admin": svc.is_admin,
    }


# ---- extension points -----------------------------------------------------------------


def upcoming_widget(db: Session, ctx: ClubContext) -> dict[str, Any]:
    perms = PermissionService(db, ctx.actor)
    svc = _svc(db, ctx, perms, get_translator(get_settings().default_locale))
    cards = svc.upcoming(3)
    first_legs = {c.team.id: c.next_leg for c in cards}
    return {"cards": cards, "legs": first_legs, "today": ctx.today()}


def profile_context(session: Session, ctx: ClubContext, athlete: Athlete) -> dict[str, Any]:
    perms = PermissionService(session, ctx.actor)
    svc = _svc(session, ctx, perms, get_translator(get_settings().default_locale))
    return {"teams": svc.for_athlete(athlete), "today": ctx.today()}


def tournament_context(session: Session, ctx: ClubContext, tournament: Any) -> dict[str, Any]:
    perms = PermissionService(session, ctx.actor)
    svc = _svc(session, ctx, perms, get_translator(get_settings().default_locale))
    teams = [t for t in svc.find() if t.tournament_id == tournament.id]
    return {
        "cards": svc.cards(teams),
        "can_write": svc.can_write(),
        "tournament_id": tournament.id,
    }


# ---- list and forms -------------------------------------------------------------------


def _list_fields(svc: TeamService, t: Translator, params: Params) -> list[Field]:
    when = tuple(Option(w, t.gettext(f"teams.filter.{w}")) for w in ("upcoming", "past"))
    status = tuple(Option(s.value, t.gettext(f"teams.status.{s.value}")) for s in TeamStatus)
    disciplines = tuple(Option(d.id, d.name) for d in svc.disciplines())
    out = [
        Field("when", t.gettext("teams.filter.when"), "choice", when, place=QUICK),
        *club_field(svc.owner_clubs(), t, params),
        Field("status", t.gettext("teams.filter.status"), "choice", status),
    ]
    if disciplines:
        label = t.gettext("teams.filter.discipline")
        out.append(Field("discipline", label, "choice", disciplines))
    return out


@web.get("/teams")
def teams_page(page: PageDep, db: DbSession, ctx: ClubCtx, perms: Perms) -> Response:
    perms.require(f"{TEAM}.read")
    svc = _svc(db, ctx, perms, page.t)
    params = multi_params(page.request.query_params.multi_items())
    fields = _list_fields(svc, page.t, params)
    bar = FilterBar(
        "teams", "/teams", fields, params, page.t, page.t.gettext("teams.filter.search")
    )
    teams = svc.find(
        status=bar.one("status"),
        when=bar.one("when"),
        club=bar.one("club"),
        discipline=bar.one("discipline"),
        q=bar.q,
    )
    return page.render(
        "teams/list.html",
        bar=bar,
        cards=svc.cards(teams),
        today=svc.today,
        **_common(svc),
    )


def _form_page(
    page: Page,
    svc: TeamService,
    team: Team | None,
    v: dict[str, Any],
    errors: dict[str, str],
) -> Response:
    return page.render(
        "teams/form.html",
        status_code=422 if errors else 200,
        team=team,
        v=v,
        errors=errors,
        tournaments=svc.tournaments(),
        **_common(svc),
    )


def _prefill(svc: TeamService, tournament_id: str) -> dict[str, Any]:
    tour = next((t for t in svc.tournaments() if t.id == tournament_id), None)
    if tour is None:
        return {}
    return {
        "tournament_id": tour.id,
        "name": tour.name,
        "starts_on": tour.starts_on,
        "ends_on": tour.ends_on,
        "destination": tour.location,
    }


@web.get("/teams/new")
def team_new(
    page: PageDep, db: DbSession, ctx: ClubCtx, perms: Perms, tournament: str = ""
) -> Response:
    perms.require(f"{TEAM}.create")
    svc = _svc(db, ctx, perms, page.t)
    v: dict[str, Any] = {"status": TeamStatus.DRAFT.value}
    clubs = svc.owner_clubs()
    if len(clubs) == 1:
        v["member_club_id"] = clubs[0].id
    v.update(_prefill(svc, tournament))
    return _form_page(page, svc, None, v, {})


@web.post("/teams/new")
async def team_create(
    request: Request, page: PageDep, db: DbSession, ctx: ClubCtx, perms: Perms
) -> Response:
    svc = _svc(db, ctx, perms, page.t)
    form = await request.form()
    raw = {k: form.get(k) for k in TEAM_FIELDS}
    try:
        team = svc.create(raw)
    except ValidationFailed as exc:
        db.rollback()
        return _form_page(page, svc, None, raw, exc.errors)
    db.commit()
    return redirect(f"/teams/{team.id}", flash=("success", "teams.flash.created"))


@web.get("/teams/{team_id}/edit")
def team_edit(team_id: str, page: PageDep, db: DbSession, ctx: ClubCtx, perms: Perms) -> Response:
    perms.require(f"{TEAM}.update", allow_propose=True)
    svc = _svc(db, ctx, perms, page.t)
    team = svc.get(team_id)
    return _form_page(page, svc, team, svc.snapshot(team, TEAM_FIELDS), {})


@web.post("/teams/{team_id}/edit")
async def team_update(
    team_id: str, request: Request, page: PageDep, db: DbSession, ctx: ClubCtx, perms: Perms
) -> Response:
    svc = _svc(db, ctx, perms, page.t)
    team = svc.get(team_id)
    form = await request.form()
    raw = {k: form.get(k) for k in TEAM_FIELDS}
    try:
        saved = svc.update(team, raw)
    except ValidationFailed as exc:
        db.rollback()
        return _form_page(page, svc, svc.get(team_id), raw, exc.errors)
    db.commit()
    flash = "athletes.flash.proposed" if saved.proposed else "teams.flash.saved"
    return redirect(f"/teams/{team_id}", flash=("info" if saved.proposed else "success", flash))


@web.post("/teams/{team_id}/delete")
def team_delete(
    team_id: str, _admin: AdminActor, page: PageDep, db: DbSession, ctx: ClubCtx, perms: Perms
) -> Response:
    svc = _svc(db, ctx, perms, page.t)
    svc.delete(svc.get(team_id))
    db.commit()
    return redirect("/teams", flash=("success", "teams.flash.deleted"))


@web.post("/teams/{team_id}/restore")
def team_restore(
    team_id: str, _admin: AdminActor, page: PageDep, db: DbSession, ctx: ClubCtx, perms: Perms
) -> Response:
    svc = _svc(db, ctx, perms, page.t)
    svc.restore(svc.get(team_id, include_deleted=True))
    db.commit()
    return redirect(f"/teams/{team_id}", flash=("success", "teams.flash.restored"))


# ---- team page ------------------------------------------------------------------------


def _flags(svc: TeamService, athlete_ids: list[str]) -> dict[str, Any]:
    """Warnings from other modules (an injury...) for athletes the viewer may see."""
    return athlete_flags(svc.session, svc.ctx, svc.perms, [i for i in athlete_ids if i], svc.t)


def _detail(
    page: Page,
    svc: TeamService,
    team: Team,
    *,
    pick: dict[str, str] | None = None,
    errors: dict[str, str] | None = None,
    status_code: int = 200,
) -> Response:
    roster = svc.roster(team)
    pick = pick or {}
    candidates: list[tuple[Athlete, str]] = []
    if svc.can_write():
        found = svc.pickable(
            team,
            q=pick.get("q", ""),
            club=pick.get("club", ""),
            discipline=pick.get("discipline", ""),
            weight=pick.get("weight", ""),
            age_group=pick.get("age", ""),
        )
        access = svc.access(a.id for a in found)
        candidates = [(a, svc.display_name(a, access[a.id])) for a in found]
    staff = svc.staff(team)
    t = page.t
    cells = {
        r.member.id: {c.key: to_cell(r.cells.get(c.key), c.kind, t) for c in roster.columns}
        for r in roster.rows
    }
    return page.render(
        "teams/team.html",
        status_code=status_code,
        team=team,
        roster=roster,
        cells=cells,
        athletes=[r for r in roster.rows if r.member.role == MemberRole.ATHLETE.value],
        reserves=[r for r in roster.rows if r.member.role == MemberRole.RESERVE.value],
        staff=staff,
        staff_names={s.id: svc.staff_name(s) for s in staff},
        staff_users=svc.staff_users() if svc.can_write() else [],
        legs=svc.leg_view(team, roster),
        candidates=candidates,
        aflags=_flags(
            svc, [a.id for a, _name in candidates] + [r.member.athlete_id for r in roster.rows]
        ),
        pick=pick,
        errors=errors or {},
        roster_text=svc.roster_text(team),
        today=svc.today,
        **_common(svc),
    )


@web.get("/teams/{team_id}")
def team_page(
    team_id: str,
    page: PageDep,
    db: DbSession,
    ctx: ClubCtx,
    perms: Perms,
    q: str = "",
    club: str = "",
    discipline: str = "",
    weight: str = "",
    age: str = "",
) -> Response:
    perms.require(f"{TEAM}.read")
    svc = _svc(db, ctx, perms, page.t)
    team = svc.get(team_id, include_deleted=ctx.actor.is_admin)
    pick = {"q": q, "club": club, "discipline": discipline, "weight": weight, "age": age}
    if page.is_htmx and page.request.headers.get("HX-Target") == "picker":
        roster_ids = {m.athlete_id for m in svc.member_rows(team)}
        found = svc.pickable(
            team, q=q, club=club, discipline=discipline, weight=weight, age_group=age
        )
        access = svc.access(a.id for a in found)
        return page.render(
            "teams/_picker_list.html",
            team=team,
            picker_rows=PICKER_ROWS,
            candidates=[
                (a, svc.display_name(a, access[a.id])) for a in found if a.id not in roster_ids
            ],
            aflags=_flags(svc, [a.id for a in found]),
        )
    return _detail(page, svc, team, pick=pick)


@web.post("/teams/{team_id}/members")
async def members_add(
    team_id: str, request: Request, page: PageDep, db: DbSession, ctx: ClubCtx, perms: Perms
) -> Response:
    svc = _svc(db, ctx, perms, page.t)
    team = svc.get(team_id)
    form = form_values(await request.form())
    ids = form.get("athlete_ids", [])
    ids = [ids] if isinstance(ids, str) else list(ids)
    role = str(form.get("role") or MemberRole.ATHLETE.value)
    back = f"/teams/{team.id}#roster"
    if not ids:
        return redirect(back, flash=("error", "teams.error.no_athletes"))
    try:
        added = svc.add_members(team, ids, role)
    except ValidationFailed:
        db.rollback()
        return redirect(back, flash=("error", "teams.error.no_athletes"))
    db.commit()
    return redirect(back, flash=("success" if added else "info", "teams.flash.members_added"))


@web.post("/teams/{team_id}/members/{member_id}")
async def member_update(
    team_id: str,
    member_id: str,
    request: Request,
    page: PageDep,
    db: DbSession,
    ctx: ClubCtx,
    perms: Perms,
) -> Response:
    svc = _svc(db, ctx, perms, page.t)
    team = svc.get(team_id)
    member = svc.member(team, member_id)
    form = form_values(await request.form())
    raw = {k: form.get(k) for k in form if k in MEMBER_FORM_FIELDS}
    # Checkboxes are absent when unticked: the form always sends a marker.
    if form.get("flags") == "1":
        raw["travels"] = form.get("travels", "")
        raw["needs_accommodation"] = form.get("needs_accommodation", "")
    back = f"/teams/{team.id}#roster"
    try:
        saved = svc.update_member(team, member, raw)
    except ValidationFailed:
        db.rollback()
        if page.is_htmx:
            return Response(status_code=422)
        return redirect(back, flash=("error", "teams.error.invalid"))
    db.commit()
    if page.is_htmx:
        return _member_row(page, svc, team, member_id, saved)
    if saved.proposed:
        return redirect(back, flash=("info", "athletes.flash.proposed"))
    return redirect(back, flash=("success", "teams.flash.saved"))


def _member_row(page: Page, svc: TeamService, team: Team, member_id: str, saved: Saved) -> Response:
    roster = svc.roster(team)
    row = next((r for r in roster.rows if r.member.id == member_id), None)
    if row is None:
        return Response(status_code=204, headers={"HX-Redirect": f"/teams/{team.id}"})
    cells = {c.key: to_cell(row.cells.get(c.key), c.kind, page.t) for c in roster.columns}
    return page.render(
        "teams/_member_row.html",
        team=team,
        r=row,
        row_cells=cells,
        roster=roster,
        proposed=saved.proposed,
        row_open=True,  # it was open on the phone when the change was made
        aflags=_flags(svc, [row.member.athlete_id]),
        **_common(svc),
    )


@web.post("/teams/{team_id}/members/{member_id}/delete")
def member_delete(
    team_id: str,
    member_id: str,
    _admin: AdminActor,
    page: PageDep,
    db: DbSession,
    ctx: ClubCtx,
    perms: Perms,
) -> Response:
    svc = _svc(db, ctx, perms, page.t)
    team = svc.get(team_id)
    svc.remove_member(team, svc.member(team, member_id))
    db.commit()
    return redirect(f"/teams/{team.id}#roster", flash=("success", "teams.flash.removed"))


# ---- staff ----------------------------------------------------------------------------

STAFF_FIELDS = ("user_id", "name", "role", "travels", "phone", "notes")


@web.post("/teams/{team_id}/staff")
async def staff_add(
    team_id: str, request: Request, page: PageDep, db: DbSession, ctx: ClubCtx, perms: Perms
) -> Response:
    svc = _svc(db, ctx, perms, page.t)
    team = svc.get(team_id)
    form = await request.form()
    try:
        svc.add_staff(team, {k: form.get(k) for k in STAFF_FIELDS})
    except ValidationFailed as exc:
        db.rollback()
        return _detail(page, svc, svc.get(team_id), errors=exc.errors, status_code=422)
    db.commit()
    return redirect(f"/teams/{team.id}#staff", flash=("success", "teams.flash.saved"))


@web.post("/teams/{team_id}/staff/{staff_id}")
async def staff_update(
    team_id: str,
    staff_id: str,
    request: Request,
    page: PageDep,
    db: DbSession,
    ctx: ClubCtx,
    perms: Perms,
) -> Response:
    svc = _svc(db, ctx, perms, page.t)
    team = svc.get(team_id)
    form = await request.form()
    try:
        svc.update_staff(
            team, svc.staff_member(team, staff_id), {k: form.get(k) for k in STAFF_FIELDS}
        )
    except ValidationFailed as exc:
        db.rollback()
        return _detail(page, svc, svc.get(team_id), errors=exc.errors, status_code=422)
    db.commit()
    return redirect(f"/teams/{team.id}#staff", flash=("success", "teams.flash.saved"))


@web.post("/teams/{team_id}/staff/{staff_id}/delete")
def staff_delete(
    team_id: str,
    staff_id: str,
    _admin: AdminActor,
    page: PageDep,
    db: DbSession,
    ctx: ClubCtx,
    perms: Perms,
) -> Response:
    svc = _svc(db, ctx, perms, page.t)
    team = svc.get(team_id)
    svc.remove_staff(team, svc.staff_member(team, staff_id))
    db.commit()
    return redirect(f"/teams/{team.id}#staff", flash=("success", "teams.flash.removed"))


# ---- logistics ------------------------------------------------------------------------

LEG_FIELDS = ("kind", "title", "place", "starts_at", "ends_at", "transport", "details", "map_url")


def _leg_raw(form: dict[str, Any]) -> dict[str, Any]:
    raw = {k: form.get(k) for k in LEG_FIELDS}
    for key in ("member_ids", "staff_ids"):
        value = form.get(key, [])
        raw[key] = [value] if isinstance(value, str) else list(value)
    return raw


@web.post("/teams/{team_id}/legs")
async def leg_add(
    team_id: str, request: Request, page: PageDep, db: DbSession, ctx: ClubCtx, perms: Perms
) -> Response:
    svc = _svc(db, ctx, perms, page.t)
    team = svc.get(team_id)
    try:
        svc.add_leg(team, _leg_raw(form_values(await request.form())))
    except ValidationFailed as exc:
        db.rollback()
        return _detail(page, svc, svc.get(team_id), errors=exc.errors, status_code=422)
    db.commit()
    return redirect(f"/teams/{team.id}#logistics", flash=("success", "teams.flash.saved"))


@web.post("/teams/{team_id}/legs/{leg_id}")
async def leg_update(
    team_id: str,
    leg_id: str,
    request: Request,
    page: PageDep,
    db: DbSession,
    ctx: ClubCtx,
    perms: Perms,
) -> Response:
    svc = _svc(db, ctx, perms, page.t)
    team = svc.get(team_id)
    try:
        svc.update_leg(team, svc.leg(team, leg_id), _leg_raw(form_values(await request.form())))
    except ValidationFailed as exc:
        db.rollback()
        return _detail(page, svc, svc.get(team_id), errors=exc.errors, status_code=422)
    db.commit()
    return redirect(f"/teams/{team.id}#logistics", flash=("success", "teams.flash.saved"))


@web.post("/teams/{team_id}/legs/{leg_id}/move")
async def leg_move(
    team_id: str,
    leg_id: str,
    request: Request,
    page: PageDep,
    db: DbSession,
    ctx: ClubCtx,
    perms: Perms,
) -> Response:
    svc = _svc(db, ctx, perms, page.t)
    team = svc.get(team_id)
    direction = -1 if (await request.form()).get("direction") == "up" else 1
    svc.move_leg(team, svc.leg(team, leg_id), direction)
    db.commit()
    return redirect(f"/teams/{team.id}#logistics")


@web.post("/teams/{team_id}/legs/{leg_id}/delete")
def leg_delete(
    team_id: str,
    leg_id: str,
    _admin: AdminActor,
    page: PageDep,
    db: DbSession,
    ctx: ClubCtx,
    perms: Perms,
) -> Response:
    svc = _svc(db, ctx, perms, page.t)
    team = svc.get(team_id)
    svc.remove_leg(team, svc.leg(team, leg_id))
    db.commit()
    return redirect(f"/teams/{team.id}#logistics", flash=("success", "teams.flash.removed"))


# ---- documents ------------------------------------------------------------------------


def _csv_response(
    svc: TeamService, team: Team, sections: str | list[str] | None, t: Translator
) -> Response:
    svc.perms.require(f"{TEAM}.export")
    picked = output.parse_sections(sections)
    sheet = output.build(svc, team, picked)
    data = output.to_csv(sheet, t)
    svc.audit_output(team, "export", picked, sheet.roster)
    svc.session.commit()
    name = output.filename(team, svc.today)
    return Response(
        data,
        media_type=CSV_TYPE,
        headers={"Content-Disposition": f'attachment; filename="{name}"'},
    )


@web.get("/teams/{team_id}/export.csv")
def team_csv(
    team_id: str,
    request: Request,
    page: PageDep,
    db: DbSession,
    ctx: ClubCtx,
    perms: Perms,
    _confirmed: Confirmed,
) -> Response:
    perms.require(f"{TEAM}.read")
    svc = _svc(db, ctx, perms, page.t)
    sections = request.query_params.getlist("sections")
    return _csv_response(svc, svc.get(team_id), sections, page.t)


@web.get("/teams/{team_id}/print")
def team_print(
    team_id: str,
    request: Request,
    page: PageDep,
    db: DbSession,
    ctx: ClubCtx,
    perms: Perms,
) -> Response:
    perms.require(f"{TEAM}.read")
    svc = _svc(db, ctx, perms, page.t)
    team = svc.get(team_id)
    picked = output.parse_sections(request.query_params.getlist("sections"))
    sheet = output.build(svc, team, picked)
    svc.audit_output(team, "print", picked, sheet.roster)
    db.commit()
    return page.render(
        "teams/print.html",
        sheet=sheet,
        team=team,
        staff_columns=output.STAFF_COLUMNS,
        who=lambda row: output.leg_who(row, page.t),
        today=ctx.today(),
    )


# ---- API ------------------------------------------------------------------------------


def _team_out(svc: TeamService, team: Team) -> TeamOut:
    card = svc.cards([team])[0]
    return TeamOut(
        id=team.id,
        name=team.name,
        tournament_id=team.tournament_id,
        discipline_id=team.discipline_id,
        member_club_id=team.member_club_id,
        starts_on=team.starts_on,
        ends_on=team.ends_on,
        destination=team.destination,
        status=team.status,
        notes=team.notes,
        members=card.total,
        confirmed=card.confirmed,
        staff=card.staff,
        deleted=team.deleted_at is not None,
    )


def _member_out(m: TeamMember, name: str) -> MemberOut:
    return MemberOut(
        id=m.id,
        athlete_id=m.athlete_id,
        name=name,
        role=m.role,
        status=m.status,
        discipline_id=m.discipline_id,
        weight_class=m.weight_class,
        age_category=m.age_category,
        travels=m.travels,
        needs_accommodation=m.needs_accommodation,
        notes=m.notes,
    )


def _staff_out(svc: TeamService, s: TeamStaff) -> StaffOut:
    return StaffOut(
        id=s.id,
        user_id=s.user_id,
        name=svc.staff_name(s),
        role=s.role,
        travels=s.travels,
        phone=s.phone,
        notes=s.notes,
    )


def _leg_out(leg: TeamLeg, people: tuple[list[str], list[str]]) -> LegOut:
    return LegOut(
        id=leg.id,
        kind=leg.kind,
        title=leg.title,
        place=leg.place,
        starts_at=leg.starts_at,
        ends_at=leg.ends_at,
        transport=leg.transport,
        details=leg.details,
        map_url=leg.map_url,
        order=leg.sort_order,
        member_ids=people[0],
        staff_ids=people[1],
    )


def _detail_out(svc: TeamService, team: Team) -> TeamDetailOut:
    roster = svc.roster(team)
    legs = svc.leg_rows(team)
    people = svc.leg_people(legs)
    visible = {r.member.id for r in roster.rows}
    return TeamDetailOut(
        **_team_out(svc, team).model_dump(),
        roster=RosterOut(
            members=[_member_out(r.member, r.name) for r in roster.rows], hidden=roster.hidden
        ),
        staff_people=[_staff_out(svc, s) for s in svc.staff(team)],
        legs=[
            _leg_out(leg, ([m for m in people[leg.id][0] if m in visible], people[leg.id][1]))
            for leg in legs
        ],
    )


def _proposal(saved: Saved, fields: list[str]) -> JSONResponse:
    assert saved.change is not None
    body = TeamProposalOut(change_id=saved.change.id, status=saved.change.status, proposed=fields)
    return JSONResponse(body.model_dump(mode="json"), status_code=202)


def _api_svc(db: Session, ctx: ClubContext, perms: PermissionService, settings: Any) -> TeamService:
    return _svc(db, ctx, perms, get_translator(settings.default_locale))


@api.get("/teams", response_model=list[TeamOut])
def api_teams(
    db: DbSession,
    ctx: ClubCtx,
    perms: Perms,
    settings: SettingsDep,
    status: str = "",
    when: str = "",
    club: str = "",
    discipline: str = "",
) -> list[TeamOut]:
    perms.require(f"{TEAM}.read")
    svc = _api_svc(db, ctx, perms, settings)
    teams = svc.find(status=status, when=when, club=club, discipline=discipline)
    return [
        TeamOut(
            **{k: getattr(c.team, k) for k in ("id", *TEAM_FIELDS)},
            members=c.total,
            confirmed=c.confirmed,
            staff=c.staff,
        )
        for c in svc.cards(teams)
    ]


@api.post("/teams", response_model=TeamDetailOut, status_code=201)
def api_team_create(
    body: TeamIn, db: DbSession, ctx: ClubCtx, perms: Perms, settings: SettingsDep
) -> TeamDetailOut:
    svc = _api_svc(db, ctx, perms, settings)
    team = svc.create(body.model_dump(mode="json"))
    db.commit()
    return _detail_out(svc, team)


@api.get("/teams/{team_id}", response_model=TeamDetailOut)
def api_team(
    team_id: str, db: DbSession, ctx: ClubCtx, perms: Perms, settings: SettingsDep
) -> TeamDetailOut:
    perms.require(f"{TEAM}.read")
    svc = _api_svc(db, ctx, perms, settings)
    return _detail_out(svc, svc.get(team_id, include_deleted=ctx.actor.is_admin))


@api.patch(
    "/teams/{team_id}",
    response_model=TeamDetailOut,
    responses={202: {"model": TeamProposalOut, "description": "Sent for approval"}},
)
def api_team_update(
    team_id: str, body: TeamIn, db: DbSession, ctx: ClubCtx, perms: Perms, settings: SettingsDep
) -> Response | TeamDetailOut:
    svc = _api_svc(db, ctx, perms, settings)
    team = svc.get(team_id)
    patch = body.model_dump(mode="json", exclude_unset=True)
    saved = svc.update(team, patch)
    db.commit()
    if saved.proposed:
        return _proposal(saved, sorted(saved.change.payload) if saved.change else [])
    return _detail_out(svc, team)


@api.delete("/teams/{team_id}", status_code=204)
def api_team_delete(
    team_id: str,
    _admin: AdminActor,
    db: DbSession,
    ctx: ClubCtx,
    perms: Perms,
    settings: SettingsDep,
) -> Response:
    svc = _api_svc(db, ctx, perms, settings)
    svc.delete(svc.get(team_id))
    db.commit()
    return Response(status_code=204)


@api.post("/teams/{team_id}/restore", response_model=TeamDetailOut)
def api_team_restore(
    team_id: str,
    _admin: AdminActor,
    db: DbSession,
    ctx: ClubCtx,
    perms: Perms,
    settings: SettingsDep,
) -> TeamDetailOut:
    svc = _api_svc(db, ctx, perms, settings)
    team = svc.get(team_id, include_deleted=True)
    svc.restore(team)
    db.commit()
    return _detail_out(svc, team)


@api.post("/teams/{team_id}/members", response_model=TeamDetailOut, status_code=201)
def api_members_add(
    team_id: str,
    body: MembersIn,
    db: DbSession,
    ctx: ClubCtx,
    perms: Perms,
    settings: SettingsDep,
) -> TeamDetailOut:
    svc = _api_svc(db, ctx, perms, settings)
    team = svc.get(team_id)
    svc.add_members(team, body.athlete_ids, body.role)
    db.commit()
    return _detail_out(svc, team)


@api.patch(
    "/teams/{team_id}/members/{member_id}",
    response_model=MemberOut,
    responses={202: {"model": TeamProposalOut, "description": "Sent for approval"}},
)
def api_member_update(
    team_id: str,
    member_id: str,
    body: MemberIn,
    db: DbSession,
    ctx: ClubCtx,
    perms: Perms,
    settings: SettingsDep,
) -> Response | MemberOut:
    svc = _api_svc(db, ctx, perms, settings)
    team = svc.get(team_id)
    member = svc.member(team, member_id)
    saved = svc.update_member(team, member, body.model_dump(mode="json", exclude_unset=True))
    db.commit()
    if saved.proposed:
        return _proposal(saved, sorted(saved.change.payload) if saved.change else [])
    row = next(r for r in svc.roster(team).rows if r.member.id == member.id)
    return _member_out(member, row.name)


@api.delete("/teams/{team_id}/members/{member_id}", status_code=204)
def api_member_delete(
    team_id: str,
    member_id: str,
    _admin: AdminActor,
    db: DbSession,
    ctx: ClubCtx,
    perms: Perms,
    settings: SettingsDep,
) -> Response:
    svc = _api_svc(db, ctx, perms, settings)
    team = svc.get(team_id)
    svc.remove_member(team, svc.member(team, member_id))
    db.commit()
    return Response(status_code=204)


@api.post("/teams/{team_id}/staff", response_model=StaffOut, status_code=201)
def api_staff_add(
    team_id: str, body: StaffIn, db: DbSession, ctx: ClubCtx, perms: Perms, settings: SettingsDep
) -> StaffOut:
    svc = _api_svc(db, ctx, perms, settings)
    team = svc.get(team_id)
    s = svc.add_staff(team, body.model_dump(mode="json"))
    db.commit()
    return _staff_out(svc, s)


@api.patch("/teams/{team_id}/staff/{staff_id}", response_model=StaffOut)
def api_staff_update(
    team_id: str,
    staff_id: str,
    body: StaffPatch,
    db: DbSession,
    ctx: ClubCtx,
    perms: Perms,
    settings: SettingsDep,
) -> StaffOut:
    svc = _api_svc(db, ctx, perms, settings)
    team = svc.get(team_id)
    s = svc.update_staff(
        team, svc.staff_member(team, staff_id), body.model_dump(mode="json", exclude_unset=True)
    )
    db.commit()
    return _staff_out(svc, s)


@api.delete("/teams/{team_id}/staff/{staff_id}", status_code=204)
def api_staff_delete(
    team_id: str,
    staff_id: str,
    _admin: AdminActor,
    db: DbSession,
    ctx: ClubCtx,
    perms: Perms,
    settings: SettingsDep,
) -> Response:
    svc = _api_svc(db, ctx, perms, settings)
    team = svc.get(team_id)
    svc.remove_staff(team, svc.staff_member(team, staff_id))
    db.commit()
    return Response(status_code=204)


@api.post("/teams/{team_id}/legs", response_model=LegOut, status_code=201)
def api_leg_add(
    team_id: str, body: LegIn, db: DbSession, ctx: ClubCtx, perms: Perms, settings: SettingsDep
) -> LegOut:
    svc = _api_svc(db, ctx, perms, settings)
    team = svc.get(team_id)
    leg = svc.add_leg(team, body.model_dump(mode="json"))
    db.commit()
    return _leg_out(leg, svc.leg_people([leg])[leg.id])


@api.patch("/teams/{team_id}/legs/{leg_id}", response_model=LegOut)
def api_leg_update(
    team_id: str,
    leg_id: str,
    body: LegPatch,
    db: DbSession,
    ctx: ClubCtx,
    perms: Perms,
    settings: SettingsDep,
) -> LegOut:
    svc = _api_svc(db, ctx, perms, settings)
    team = svc.get(team_id)
    leg = svc.patch_leg(
        team, svc.leg(team, leg_id), body.model_dump(mode="json", exclude_unset=True)
    )
    db.commit()
    members, staff = svc.leg_people([leg])[leg.id]
    visible = {r.member.id for r in svc.roster(team).rows}
    return _leg_out(leg, ([m for m in members if m in visible], staff))


@api.delete("/teams/{team_id}/legs/{leg_id}", status_code=204)
def api_leg_delete(
    team_id: str,
    leg_id: str,
    _admin: AdminActor,
    db: DbSession,
    ctx: ClubCtx,
    perms: Perms,
    settings: SettingsDep,
) -> Response:
    svc = _api_svc(db, ctx, perms, settings)
    team = svc.get(team_id)
    svc.remove_leg(team, svc.leg(team, leg_id))
    db.commit()
    return Response(status_code=204)


@api.get(
    "/teams/{team_id}/export.csv",
    response_class=Response,
    responses={200: {"content": {"text/csv": {}}, "description": "UTF-8 CSV with BOM, `;`"}},
)
def api_team_csv(
    team_id: str,
    request: Request,
    db: DbSession,
    ctx: ClubCtx,
    perms: Perms,
    settings: SettingsDep,
    _confirmed: Confirmed,
) -> Response:
    perms.require(f"{TEAM}.read")
    svc = _api_svc(db, ctx, perms, settings)
    t = get_translator(settings.default_locale)
    return _csv_response(svc, svc.get(team_id), request.query_params.getlist("sections"), t)
