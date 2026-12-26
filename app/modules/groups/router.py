"""Schedule ("/schedule"), groups ("/schedule/groups", under the same menu entry) and
their API."""

from __future__ import annotations

from datetime import date, timedelta
from typing import Any

from fastapi import Request
from fastapi.responses import Response
from sqlalchemy.orm import Session

from app.core.auth.deps import ClubCtx, DbSession, Perms
from app.core.config import get_settings
from app.core.context import ClubContext
from app.core.errors import ValidationFailed
from app.core.filters import MAX_QUERY, FilterBar, multi_params
from app.core.i18n import get_translator
from app.core.modules.registry import FactItem
from app.core.names import finder
from app.core.rbac.service import PermissionDenied, PermissionService
from app.core.web.release import APIRouter
from app.core.web.templating import PageDep, redirect
from app.modules.athletes.models import Athlete
from app.modules.groups.change_routes import change_out
from app.modules.groups.changes import ChangeService, off_note
from app.modules.groups.filters import (
    matching,
    matching_days,
    mine_field,
    only,
    quick_fields,
)
from app.modules.groups.models import TrainingGroup, TrainingSlot
from app.modules.groups.plans import PlanService
from app.modules.groups.schemas import (
    GroupIn,
    GroupOut,
    MemberOut,
    MembersIn,
    ScheduleCellOut,
    SlotIn,
    SlotOut,
    WaitlistEntryOut,
    WaitlistIn,
    WaitlistMoveIn,
)
from app.modules.groups.service import (
    CANDIDATES,
    COLORS,
    DEFAULT_LENGTH,
    GROUP,
    WEEKDAYS,
    Day,
    GroupService,
    group_service,
    in_range,
    monday_of,
    slot_summary,
    week_or_today,
)

web = APIRouter(include_in_schema=False)
api = APIRouter(tags=["groups"])

FIELDS = (
    "name",
    "member_club_id",
    "discipline_id",
    "coach_user_id",
    "responsible_user_id",
    "color",
    "note",
    "capacity",
)
# Refusals of "add to the group" that the page answers with the offer of the queue.
PLACE_ERRORS = ("groups.error.full", "groups.error.not_enough_places")


def _day(raw: str | None) -> date | None:
    try:
        return date.fromisoformat(raw or "")
    except ValueError:
        return None


def _club(svc: GroupService, raw: str) -> str:
    return raw if raw in {c.id for c in svc.clubs()} else ""


# ---- schedule -------------------------------------------------------------------------


def _open_day(days: list[Day], asked: date | None, today: date) -> date | None:
    shown = {d.day for d in days}
    if asked in shown:
        return asked
    if today in shown:
        return today
    return next((d.day for d in days if d.cells), None)


@web.get("/schedule")
def schedule_page(
    request: Request,
    page: PageDep,
    db: DbSession,
    ctx: ClubCtx,
    perms: Perms,
    week: str = "",
    day: str = "",
) -> Response:
    """``day``: the week of this day, and the day itself open on a phone (a link to one
    training). Without it today is open, in another week the first day with trainings."""
    perms.require(f"{GROUP}.read")
    svc = GroupService(db, ctx, perms)
    today = ctx.today()
    asked = _day(day)
    monday = week_or_today(asked or _day(week), today)
    groups = svc.groups()
    params = multi_params(request.query_params.multi_items())
    others = svc.substitutes_between(monday, monday + timedelta(days=6))
    fields = quick_fields(svc, groups, page.t, params, others)
    if svc.leads_any() or svc.substitutes_any(monday, monday + timedelta(days=6)):
        fields.append(mine_field(page.t))
    keep = [("week", monday.isoformat())]
    bar = FilterBar("schedule", "/schedule", fields, params, page.t, keep=keep)
    days = svc.week(monday, today=today, mine=bool(bar.one("mine")))
    matching_days(svc, bar, days)
    return page.render(
        "groups/schedule.html",
        days=days,
        open_day=_open_day(days, asked, today),
        monday=monday,
        sunday=monday + timedelta(days=6),
        prev=(monday - timedelta(days=7)).isoformat(),
        next=(monday + timedelta(days=7)).isoformat(),
        this_week=monday == monday_of(today),
        bar=bar,
        themes=PlanService(db, ctx, perms).themes(monday, groups),
        today=today,
        total=sum(len(d.cells) for d in days),
        has_groups=bool(groups),
        coaches=svc.coach_names(c.group for d in days for c in d.cells),
        people=svc.people(
            c.change.substitute_user_id for d in days for c in d.cells if c.change is not None
        ),
        club_labels={c.id: c.label for c in svc.clubs()} if not bar.one("club") else {},
        can_write=svc.can_write(),
        can_mark=any(c.href for d in days for c in d.cells),
    )


# ---- groups ---------------------------------------------------------------------------


@web.get("/schedule/groups")
def groups_page(
    request: Request, page: PageDep, db: DbSession, ctx: ClubCtx, perms: Perms, show: str = ""
) -> Response:
    perms.require(f"{GROUP}.read")
    svc = GroupService(db, ctx, perms)
    show_all = show == "all"
    everything = svc.groups(include_inactive=show_all)
    places = svc.places(everything)
    text = page.t.gettext
    params = multi_params(request.query_params.multi_items())
    fields = quick_fields(svc, everything, page.t, params)
    if any(p.capacity is not None for p in places.values()):
        label, free = text("groups.filter.places"), text("groups.filter.places_free")
        fields.append(only("places", label, free, "training", "free"))
    if any(svc.owns(g) for g in everything):
        fields.append(mine_field(page.t, "training"))
    if any(g.coach_user_id is None for g in everything):
        label, nobody = text("groups.filter.leader"), text("groups.filter.leader_none")
        fields.append(only("leader", label, nobody, "training", "none"))
    bar = FilterBar(
        "groups",
        "/schedule/groups",
        fields,
        params,
        page.t,
        placeholder=text("groups.search.placeholder"),
        keep=[("show", "all" if show_all else "")],
    )
    named = finder(bar.q)
    groups = [
        g
        for g in matching(svc, bar, everything)
        if named(g.name)
        and not (bar.one("places") and places[g.id].full)
        and not (bar.one("leader") and g.coach_user_id)
    ]
    slots = svc.slots(groups, ctx.today())
    return page.render(
        "groups/list.html",
        bar=bar,
        groups=groups,
        counts=svc.member_counts([g.id for g in groups]),
        places=places,
        summary={g.id: slot_summary(s for s in slots if s.group_id == g.id) for g in groups},
        clubs={c.id: c for c in svc.clubs()},
        show_all=show_all,
        disciplines={d.id: d for d in svc.disciplines()},
        coaches=svc.coach_names(groups),
        can_write=svc.can_write(),
    )


def _form(
    page: Any,
    svc: GroupService,
    group: TrainingGroup | None,
    values: dict[str, Any],
    errors: dict[str, str],
) -> Response:
    people = svc.responsible_choices(group)
    # Who has no e-mail or phone is offered disabled, with the reason (the server refuses
    # him too); the group's own responsible person stays choosable.
    reachable = svc.reachable(people)
    if group is not None and group.responsible_user_id:
        reachable.add(group.responsible_user_id)
    return page.render(  # type: ignore[no-any-return]
        "groups/form.html",
        status_code=422 if errors else 200,
        group=group,
        v=values,
        errors=errors,
        clubs=list(svc.clubs()),
        disciplines=svc.discipline_choices(group),
        coaches=svc.coach_choices(group),
        hidden_coach=svc.hidden_coach(group),
        responsibles=people,
        reachable=reachable,
        hidden_responsible=svc.hidden_coach(group, "responsible_user_id"),
        colors=COLORS,
    )


def _values(group: TrainingGroup) -> dict[str, Any]:
    return {**{k: getattr(group, k) or "" for k in FIELDS}, "is_active": group.is_active}


@web.get("/schedule/groups/new")
def group_new(page: PageDep, db: DbSession, ctx: ClubCtx, perms: Perms) -> Response:
    perms.require(f"{GROUP}.create")
    svc = GroupService(db, ctx, perms)
    clubs = svc.clubs()
    start = {"color": "sky", "member_club_id": clubs[0].id if len(clubs) == 1 else ""}
    if not ctx.actor.is_admin:  # the coach who makes a group leads it
        start["coach_user_id"] = ctx.actor.user_id or ""
    return _form(page, svc, None, start, {})


@web.post("/schedule/groups/new")
async def group_create(
    request: Request, page: PageDep, db: DbSession, ctx: ClubCtx, perms: Perms
) -> Response:
    perms.require(f"{GROUP}.create")
    svc = GroupService(db, ctx, perms)
    form = await request.form()
    raw = {k: str(form.get(k) or "") for k in FIELDS}
    try:
        group = svc.create(raw)
    except ValidationFailed as exc:
        db.rollback()
        return _form(page, svc, None, raw, exc.errors)
    db.commit()
    return redirect(f"/schedule/groups/{group.id}", flash=("success", "groups.flash.created"))


def _group_page(
    page: Any,
    svc: GroupService,
    group: TrainingGroup,
    errors: dict[str, str],
    slot: dict[str, Any],
    picked: list[str] | None = None,
    everyone: bool = False,
) -> Response:
    can_write = svc.can_write()
    sees_people = svc.sees_people()
    waiting = svc.waiting(group) if sees_people else []
    limit = None if everyone else CANDIDATES
    offered, found = svc.offered(group, "", picked or (), limit) if can_write else ([], 0)
    plans = PlanService(svc.session, svc.ctx, svc.perms)
    today = svc.ctx.today()
    responsible = svc.responsible_person(group)
    trainings = ChangeService(svc.session, svc.ctx, svc.perms).upcoming(group)
    return page.render(  # type: ignore[no-any-return]
        "groups/group.html",
        show_plan=plans.can_read(),
        plan=plans.get(group, today) if plans.can_read() else None,
        monday=monday_of(today),
        status_code=422 if errors else 200,
        group=group,
        member_club=next((c for c in svc.clubs() if c.id == group.member_club_id), None),
        discipline=next(
            (d for d in svc.discipline_choices(group) if d.id == group.discipline_id), None
        ),
        coach=svc.hidden_coach(group)
        or next((u for u in svc.coach_choices(group) if u.id == group.coach_user_id), None),
        responsible=responsible,
        # The responsible person's contacts: for the staff, on this page only.
        contacts=svc.contacts(responsible) if responsible and svc.sees_contacts() else None,
        today=today,
        sees_people=sees_people,
        members=svc.members(group) if sees_people else [],
        candidates=offered,
        found=found,
        places=svc.places([group])[group.id],
        waiting=waiting,
        picked=set(picked or ()),
        is_admin=svc.ctx.actor.is_admin,
        slots=svc.slots([group], today),
        trainings=trainings,
        people=svc.people(o.change.substitute_user_id for o in trainings if o.change is not None),
        weekdays=WEEKDAYS,
        default_length=DEFAULT_LENGTH,
        can_write=can_write,
        can_open_athlete=svc.perms.can("athlete.core.read"),
        errors=errors,
        slot=slot,
    )


@web.get("/schedule/groups/{group_id}")
def group_page(
    group_id: str,
    request: Request,
    page: PageDep,
    db: DbSession,
    ctx: ClubCtx,
    perms: Perms,
    q: str = "",
    candidates: str = "",
) -> Response:
    """The search of "add to the group" (static/js/keep-ticks.js) asks for the names
    alone; ``candidates=all`` offers everybody at once, for a browser without scripts."""
    perms.require(f"{GROUP}.read")
    svc = GroupService(db, ctx, perms)
    group = svc.get(group_id)
    if request.headers.get("HX-Target") == "candidates":
        perms.require(f"{GROUP}.update")
        rows, found = svc.offered(group, q[:MAX_QUERY])
        return page.render(
            "groups/_candidates.html", group=group, candidates=rows, found=found, picked=set()
        )
    return _group_page(page, svc, group, {}, {}, everyone=candidates == "all")


@web.get("/schedule/groups/{group_id}/edit")
def group_edit(group_id: str, page: PageDep, db: DbSession, ctx: ClubCtx, perms: Perms) -> Response:
    perms.require(f"{GROUP}.update")
    svc = GroupService(db, ctx, perms)
    group = svc.get(group_id)
    return _form(page, svc, group, _values(group), {})


@web.post("/schedule/groups/{group_id}/edit")
async def group_update(
    group_id: str, request: Request, page: PageDep, db: DbSession, ctx: ClubCtx, perms: Perms
) -> Response:
    perms.require(f"{GROUP}.update")
    svc = GroupService(db, ctx, perms)
    group = svc.get(group_id)
    form = await request.form()
    raw: dict[str, Any] = {k: str(form.get(k) or "") for k in FIELDS}
    raw["is_active"] = bool(form.get("is_active"))
    try:
        svc.update(group, raw, ctx.today())
    except ValidationFailed as exc:
        db.rollback()
        return _form(page, svc, group, raw, exc.errors)
    db.commit()
    return redirect(f"/schedule/groups/{group.id}", flash=("success", "groups.flash.saved"))


def _settle(db: Session, svc: GroupService, group: TrainingGroup, today: date) -> None:
    """A place freed up unnoticed goes to the queue, committed on its own: a refusal of
    the change that follows (rolled back) must not undo it."""
    if svc.settle(group, today):
        db.commit()


@web.post("/schedule/groups/{group_id}/members")
async def members_add(
    group_id: str, request: Request, page: PageDep, db: DbSession, ctx: ClubCtx, perms: Perms
) -> Response:
    perms.require(f"{GROUP}.update")
    svc = GroupService(db, ctx, perms)
    group = svc.get(group_id)
    form = await request.form()
    back = f"/schedule/groups/{group.id}#members"
    ids = [str(v) for v in form.getlist("athlete_id")]
    _settle(db, svc, group, ctx.today())
    try:
        svc.add_members(group, ids, ctx.today(), over_limit=bool(form.get("over_limit")))
    except ValidationFailed as exc:
        db.rollback()
        key = next(iter(exc.errors.values()))
        if key in PLACE_ERRORS:
            # No place: the page says so and keeps the choice for "add to the queue".
            return _group_page(page, svc, group, {"athlete_ids": key}, {}, ids)
        return redirect(back, flash=("error", key))
    db.commit()
    return redirect(back, flash=("success", "groups.flash.members_added"))


@web.post("/schedule/groups/{group_id}/members/{athlete_id}/remove")
def member_remove(
    group_id: str, athlete_id: str, db: DbSession, ctx: ClubCtx, perms: Perms
) -> Response:
    perms.require(f"{GROUP}.update")
    svc = GroupService(db, ctx, perms)
    group = svc.get(group_id)
    svc.remove_member(group, athlete_id, ctx.today())
    db.commit()
    return redirect(
        f"/schedule/groups/{group.id}#members", flash=("success", "groups.flash.member_removed")
    )


@web.post("/schedule/groups/{group_id}/waitlist")
async def waitlist_add(
    group_id: str, request: Request, db: DbSession, ctx: ClubCtx, perms: Perms
) -> Response:
    perms.require(f"{GROUP}.update")
    svc = GroupService(db, ctx, perms)
    group = svc.get(group_id)
    form = await request.form()
    back = f"/schedule/groups/{group.id}#waitlist"
    ids = [str(v) for v in form.getlist("athlete_id")]
    _settle(db, svc, group, ctx.today())
    try:
        svc.add_waiting(group, ids, str(form.get("waitlist_note") or ""), ctx.today())
    except ValidationFailed as exc:
        db.rollback()
        return redirect(back, flash=("error", next(iter(exc.errors.values()))))
    db.commit()
    return redirect(back, flash=("success", "groups.flash.waitlist_added"))


@web.post("/schedule/groups/{group_id}/waitlist/{entry_id}/move")
async def waitlist_move(
    group_id: str, entry_id: str, request: Request, db: DbSession, ctx: ClubCtx, perms: Perms
) -> Response:
    perms.require(f"{GROUP}.update")
    svc = GroupService(db, ctx, perms)
    group = svc.get(group_id)
    form = await request.form()
    back = f"/schedule/groups/{group.id}#waitlist"
    try:
        svc.move_waiting(group, entry_id, direction=str(form.get("direction") or ""))
    except ValidationFailed as exc:
        db.rollback()
        return redirect(back, flash=("error", next(iter(exc.errors.values()))))
    db.commit()
    return redirect(back, flash=("success", "groups.flash.waitlist_moved"))


@web.post("/schedule/groups/{group_id}/waitlist/{entry_id}/remove")
def waitlist_remove(
    group_id: str, entry_id: str, db: DbSession, ctx: ClubCtx, perms: Perms
) -> Response:
    perms.require(f"{GROUP}.update")
    svc = GroupService(db, ctx, perms)
    group = svc.get(group_id)
    svc.remove_waiting(group, entry_id, ctx.today())
    db.commit()
    return redirect(
        f"/schedule/groups/{group.id}#waitlist", flash=("success", "groups.flash.waitlist_removed")
    )


@web.post("/schedule/groups/{group_id}/slots")
async def slot_add(
    group_id: str, request: Request, page: PageDep, db: DbSession, ctx: ClubCtx, perms: Perms
) -> Response:
    perms.require(f"{GROUP}.update")
    svc = GroupService(db, ctx, perms)
    group = svc.get(group_id)
    form = await request.form()
    fields = ("weekday", "starts_at", "ends_at", "place", "started_on")
    raw = {k: str(form.get(k) or "") for k in fields}
    try:
        svc.add_slot(group, raw, ctx.today())
    except ValidationFailed as exc:
        db.rollback()
        return _group_page(page, svc, group, exc.errors, raw)
    db.commit()
    return redirect(
        f"/schedule/groups/{group.id}#slots", flash=("success", "groups.flash.slot_added")
    )


@web.post("/schedule/groups/{group_id}/slots/{slot_id}/remove")
def slot_remove(group_id: str, slot_id: str, db: DbSession, ctx: ClubCtx, perms: Perms) -> Response:
    perms.require(f"{GROUP}.update")
    svc = GroupService(db, ctx, perms)
    group = svc.get(group_id)
    try:
        svc.end_slot(group, slot_id, ctx.today())
    except ValidationFailed as exc:
        db.rollback()
        return redirect(
            f"/schedule/groups/{group_id}#trainings",
            flash=("error", next(iter(exc.errors.values()))),
        )
    db.commit()
    return redirect(
        f"/schedule/groups/{group.id}#slots", flash=("success", "groups.flash.slot_removed")
    )


# ---- what the module adds to other pages ----------------------------------------------


def profile_context(session: Session, ctx: ClubContext, athlete: Athlete) -> dict[str, Any]:
    svc = group_service(session, ctx)
    return {
        "groups": svc.of_athlete(athlete, ctx.today()),
        "waiting": svc.waiting_of_athlete(athlete),
    }


def home_today(session: Session, ctx: ClubContext) -> list[FactItem]:
    """Today's trainings by the schedule; each opens its marking sheet (or the schedule
    for those who do not mark attendance). One that is cancelled or moved to another
    date is crossed out, with the reason, and is not counted."""
    svc = group_service(session, ctx)
    cells = svc.today(ctx.today())
    # Several member clubs may have a group of the same name: say whose it is.
    clubs = {c.id: c.label for c in svc.clubs()}
    if len({c.group.member_club_id for c in cells}) < 2:
        clubs = {}
    t = get_translator(get_settings().default_locale)
    return [
        FactItem(
            f"{c.starts_at} {c.group.name}"
            + (f" ({clubs[c.group.member_club_id]})" if c.group.member_club_id in clubs else ""),
            c.href or f"/schedule?day={c.day.isoformat()}",
            off=off_note(t, c.training),
        )
        for c in cells
    ]


# ---- API ------------------------------------------------------------------------------


def _slot_out(s: TrainingSlot) -> SlotOut:
    return SlotOut(
        id=s.id,
        weekday=s.weekday,
        starts_at=s.starts_at,
        ends_at=s.ends_at,
        place=s.place,
        started_on=s.started_on,
    )


def _out(svc: GroupService, groups: list[TrainingGroup]) -> list[GroupOut]:
    counts = svc.member_counts([g.id for g in groups])
    places = svc.places(groups)
    slots = svc.slots(groups, svc.ctx.today())
    sees_note = svc.sees_people()  # the coach's own words, not a part of the schedule
    return [
        GroupOut(
            id=g.id,
            name=g.name,
            member_club_id=g.member_club_id,
            discipline_id=g.discipline_id,
            coach_user_id=g.coach_user_id,
            responsible_user_id=g.responsible_user_id,
            unattended=g.unattended,
            color=g.color,
            note=g.note if sees_note else None,
            is_active=g.is_active,
            members=counts.get(g.id, 0),
            capacity=g.capacity,
            places_taken=places[g.id].taken,
            places_free=places[g.id].free,
            is_full=places[g.id].full,
            waiting=places[g.id].waiting,
            slots=[_slot_out(s) for s in slots if s.group_id == g.id],
        )
        for g in groups
    ]


def _people_service(db: Session, ctx: ClubContext, perms: PermissionService) -> GroupService:
    perms.require(f"{GROUP}.read")
    svc = GroupService(db, ctx, perms)
    if not svc.sees_people():
        raise PermissionDenied("athlete.core.read")
    return svc


def _members_out(svc: GroupService, group: TrainingGroup) -> list[MemberOut]:
    return [
        MemberOut(athlete_id=a.id, athlete_name=a.full_name, joined_on=m.joined_on)
        for m, a in svc.members(group)
    ]


@api.get("/groups", response_model=list[GroupOut])
def api_groups(
    db: DbSession, ctx: ClubCtx, perms: Perms, club: str = "", inactive: bool = False
) -> list[GroupOut]:
    """Training groups the caller may see, with their weekly slots. ``club``: a member
    club id; ``inactive``: also the switched-off groups."""
    perms.require(f"{GROUP}.read")
    svc = GroupService(db, ctx, perms)
    return _out(svc, svc.groups(member_club_id=_club(svc, club), include_inactive=inactive))


@api.post("/groups", response_model=GroupOut, status_code=201)
def api_group_create(body: GroupIn, db: DbSession, ctx: ClubCtx, perms: Perms) -> GroupOut:
    perms.require(f"{GROUP}.create")
    svc = GroupService(db, ctx, perms)
    group = svc.create(body.model_dump(exclude_unset=True))
    db.commit()
    return _out(svc, [group])[0]


@api.get("/groups/{group_id}", response_model=GroupOut)
def api_group(group_id: str, db: DbSession, ctx: ClubCtx, perms: Perms) -> GroupOut:
    perms.require(f"{GROUP}.read")
    svc = GroupService(db, ctx, perms)
    return _out(svc, [svc.get(group_id)])[0]


@api.patch("/groups/{group_id}", response_model=GroupOut)
def api_group_update(
    group_id: str, body: GroupIn, db: DbSession, ctx: ClubCtx, perms: Perms
) -> GroupOut:
    """Change the fields that are sent. An empty string (or null) clears the discipline,
    the coach, the responsible person or the note; ``is_active: false`` takes the group
    off the schedule. A group keeps a coach or a responsible person."""
    perms.require(f"{GROUP}.update")
    svc = GroupService(db, ctx, perms)
    group = svc.update(svc.get(group_id), body.model_dump(exclude_unset=True), ctx.today())
    db.commit()
    return _out(svc, [group])[0]


@api.get("/groups/{group_id}/members", response_model=list[MemberOut])
def api_members(group_id: str, db: DbSession, ctx: ClubCtx, perms: Perms) -> list[MemberOut]:
    """Who is in the group. Reading the schedule is not enough (``sees_people``)."""
    svc = _people_service(db, ctx, perms)
    return _members_out(svc, svc.get(group_id))


@api.post("/groups/{group_id}/members", response_model=list[MemberOut])
def api_members_add(
    group_id: str, body: MembersIn, db: DbSession, ctx: ClubCtx, perms: Perms
) -> list[MemberOut]:
    """Add active athletes of the group's member club; those already in it are skipped.
    Answers with the members of the group. A group with a limit of places refuses more
    athletes than it has free places (422, ``groups.error.full`` or
    ``groups.error.not_enough_places``): put them in the queue with
    ``POST /groups/{group_id}/waitlist``. ``over_limit: true`` adds them anyway; only an
    administrator may send it (403 otherwise) and it is written to the audit log."""
    perms.require(f"{GROUP}.update")
    svc = GroupService(db, ctx, perms)
    group = svc.get(group_id)
    _settle(db, svc, group, ctx.today())
    svc.add_members(group, body.athlete_ids, ctx.today(), over_limit=body.over_limit)
    db.commit()
    return _members_out(svc, group)


@api.delete("/groups/{group_id}/members/{athlete_id}", status_code=204)
def api_member_remove(
    group_id: str, athlete_id: str, db: DbSession, ctx: ClubCtx, perms: Perms
) -> Response:
    """The athlete leaves the group today (nothing is deleted; needs the write level).
    In a group with a limit the freed place goes to the first of the queue at once."""
    perms.require(f"{GROUP}.update")
    svc = GroupService(db, ctx, perms)
    svc.remove_member(svc.get(group_id), athlete_id, ctx.today())
    db.commit()
    return Response(status_code=204)


def _waitlist_out(svc: GroupService, group: TrainingGroup) -> list[WaitlistEntryOut]:
    return [
        WaitlistEntryOut(
            id=w.entry.id,
            athlete_id=w.athlete.id,
            athlete_name=w.athlete.full_name,
            position=w.position,
            added_on=w.entry.added_on,
            note=w.entry.note,
            added_by=w.entry.created_by,
        )
        for w in svc.waiting(group)
    ]


@api.get("/groups/{group_id}/waitlist", response_model=list[WaitlistEntryOut])
def api_waitlist(
    group_id: str, db: DbSession, ctx: ClubCtx, perms: Perms
) -> list[WaitlistEntryOut]:
    """The queue of the group: who waits for a place, the first to move in first. Reading
    the schedule is not enough (``sees_people``)."""
    svc = _people_service(db, ctx, perms)
    return _waitlist_out(svc, svc.get(group_id))


@api.post("/groups/{group_id}/waitlist", response_model=list[WaitlistEntryOut], status_code=201)
def api_waitlist_add(
    group_id: str, body: WaitlistIn, db: DbSession, ctx: ClubCtx, perms: Perms
) -> list[WaitlistEntryOut]:
    """Put active athletes of the group's member club at the end of the queue; those
    already in it are skipped. Only a group with a limit and without free places has a
    queue, and a member of the group never waits for it. Answers with the queue."""
    perms.require(f"{GROUP}.update")
    svc = GroupService(db, ctx, perms)
    group = svc.get(group_id)
    _settle(db, svc, group, ctx.today())
    svc.add_waiting(group, body.athlete_ids, body.note, ctx.today())
    db.commit()
    return _waitlist_out(svc, group)


@api.post("/groups/{group_id}/waitlist/{entry_id}/move", response_model=list[WaitlistEntryOut])
def api_waitlist_move(
    group_id: str, entry_id: str, body: WaitlistMoveIn, db: DbSession, ctx: ClubCtx, perms: Perms
) -> list[WaitlistEntryOut]:
    """Move an entry to ``position`` (1 is the first; past the end means the last), or
    one step ``direction``. Answers with the queue."""
    perms.require(f"{GROUP}.update")
    svc = GroupService(db, ctx, perms)
    group = svc.get(group_id)
    svc.move_waiting(group, entry_id, position=body.position, direction=body.direction or "")
    db.commit()
    return _waitlist_out(svc, group)


@api.delete("/groups/{group_id}/waitlist/{entry_id}", status_code=204)
def api_waitlist_remove(
    group_id: str, entry_id: str, db: DbSession, ctx: ClubCtx, perms: Perms
) -> Response:
    """Take an entry out of the queue (needs the write level)."""
    perms.require(f"{GROUP}.update")
    svc = GroupService(db, ctx, perms)
    svc.remove_waiting(svc.get(group_id), entry_id, ctx.today())
    db.commit()
    return Response(status_code=204)


@api.post("/groups/{group_id}/slots", response_model=SlotOut, status_code=201)
def api_slot_add(group_id: str, body: SlotIn, db: DbSession, ctx: ClubCtx, perms: Perms) -> SlotOut:
    perms.require(f"{GROUP}.update")
    svc = GroupService(db, ctx, perms)
    slot = svc.add_slot(svc.get(group_id), body.model_dump(mode="json"), ctx.today())
    db.commit()
    return _slot_out(slot)


@api.delete("/groups/{group_id}/slots/{slot_id}", status_code=204)
def api_slot_remove(
    group_id: str, slot_id: str, db: DbSession, ctx: ClubCtx, perms: Perms
) -> Response:
    """Take the slot off the schedule from today on; past weeks keep it (needs the
    write level). Refused (422) while one of its coming trainings is cancelled, moved or
    has a substitute: withdraw these changes first."""
    perms.require(f"{GROUP}.update")
    svc = GroupService(db, ctx, perms)
    svc.end_slot(svc.get(group_id), slot_id, ctx.today())
    db.commit()
    return Response(status_code=204)


@api.get("/schedule", response_model=list[ScheduleCellOut])
def api_schedule(
    db: DbSession,
    ctx: ClubCtx,
    perms: Perms,
    week: date | None = None,
    club: str = "",
    mine: bool = False,
) -> list[ScheduleCellOut]:
    """The trainings of one week (Monday to Sunday) in time order. ``week``: any date
    of that week, default: today; ``mine``: only the trainings the caller leads (as the
    coach or the responsible person of the group, or instead of its coach). A training
    that is cancelled or moved to another date stays on its day with its ``state``."""
    perms.require(f"{GROUP}.read")
    svc = GroupService(db, ctx, perms)
    today = ctx.today()
    if week is not None and not in_range(week):
        raise ValidationFailed({"week": "groups.error.week"})
    days = svc.week(
        monday_of(week or today), today=today, member_club_id=_club(svc, club), mine=mine
    )
    return [
        ScheduleCellOut(
            date=c.day,
            weekday=c.day.isoweekday(),
            starts_at=c.starts_at,
            ends_at=c.ends_at,
            place=c.place,
            group_id=c.group.id,
            group_name=c.group.name,
            member_club_id=c.group.member_club_id,
            discipline_id=c.group.discipline_id,
            coach_user_id=c.group.coach_user_id,
            members=c.members,
            session_id=c.session_id,
            present=c.present,
            slot_id=c.slot.id,
            state=c.state,
            substitute_user_id=c.training.substitute_id,
            change=change_out(c.change) if c.change is not None else None,
        )
        for d in days
        for c in d.cells
    ]
