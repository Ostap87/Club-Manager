"""Schedule ("/schedule"), groups ("/schedule/groups", under the same menu entry) and
their API."""

from __future__ import annotations

from datetime import date, timedelta
from typing import Any

from fastapi import APIRouter, Request
from fastapi.responses import Response
from sqlalchemy.orm import Session

from app.core.auth.deps import ClubCtx, DbSession, Perms
from app.core.context import ClubContext
from app.core.errors import ValidationFailed
from app.core.web.templating import PageDep, redirect
from app.modules.athletes.models import Athlete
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
)
from app.modules.groups.service import (
    COLORS,
    GROUP,
    WEEKDAYS,
    GroupService,
    group_service,
    in_range,
    monday_of,
    slot_summary,
    week_or_today,
)

web = APIRouter(include_in_schema=False)
api = APIRouter(tags=["groups"])

FIELDS = ("name", "member_club_id", "discipline_id", "coach_user_id", "color", "note")


def _day(raw: str | None) -> date | None:
    try:
        return date.fromisoformat(raw or "")
    except ValueError:
        return None


def _club(svc: GroupService, raw: str) -> str:
    return raw if raw in {c.id for c in svc.clubs()} else ""


# ---- schedule -------------------------------------------------------------------------


@web.get("/schedule")
def schedule_page(
    page: PageDep,
    db: DbSession,
    ctx: ClubCtx,
    perms: Perms,
    week: str = "",
    club: str = "",
    mine: str = "",
) -> Response:
    perms.require(f"{GROUP}.read")
    svc = GroupService(db, ctx, perms)
    today = date.today()
    monday = week_or_today(_day(week), today)
    club_id = _club(svc, club)
    leads = svc.leads_any()
    only_mine = leads and mine == "1"
    days = svc.week(monday, today=today, member_club_id=club_id, mine=only_mine)
    query = "".join(
        f"&{k}={v}" for k, v in (("club", club_id), ("mine", "1" if only_mine else "")) if v
    )
    return page.render(
        "groups/schedule.html",
        days=days,
        monday=monday,
        sunday=monday + timedelta(days=6),
        prev=(monday - timedelta(days=7)).isoformat(),
        next=(monday + timedelta(days=7)).isoformat(),
        this_week=monday == monday_of(today),
        base="/schedule",
        themes=PlanService(db, ctx, perms).themes(monday, svc.groups()),
        today=today,
        clubs=list(svc.clubs()),
        club_id=club_id,
        leads=leads,
        mine=only_mine,
        query=query,
        total=sum(len(d.cells) for d in days),
        has_groups=bool(svc.groups()),
        coaches={u.id: u for u in svc.coaches()},
        club_labels={c.id: c.label for c in svc.clubs()} if not club_id else {},
        can_write=svc.can_write(),
    )


# ---- groups ---------------------------------------------------------------------------


@web.get("/schedule/groups")
def groups_page(
    page: PageDep, db: DbSession, ctx: ClubCtx, perms: Perms, club: str = "", show: str = ""
) -> Response:
    perms.require(f"{GROUP}.read")
    svc = GroupService(db, ctx, perms)
    club_id = _club(svc, club)
    show_all = show == "all"
    groups = svc.groups(member_club_id=club_id, include_inactive=show_all)
    slots = svc.slots(groups, date.today())
    return page.render(
        "groups/list.html",
        groups=groups,
        counts=svc.member_counts([g.id for g in groups]),
        summary={g.id: slot_summary(s for s in slots if s.group_id == g.id) for g in groups},
        clubs={c.id: c for c in svc.clubs()},
        club_id=club_id,
        show_all=show_all,
        disciplines={d.id: d for d in svc.disciplines()},
        coaches={u.id: u for u in svc.coaches()},
        can_write=svc.can_write(),
    )


def _form(
    page: Any,
    svc: GroupService,
    group: TrainingGroup | None,
    values: dict[str, Any],
    errors: dict[str, str],
) -> Response:
    return page.render(  # type: ignore[no-any-return]
        "groups/form.html",
        status_code=422 if errors else 200,
        group=group,
        v=values,
        errors=errors,
        clubs=list(svc.clubs()),
        disciplines=svc.discipline_choices(group),
        coaches=svc.coach_choices(group),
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
    if not ctx.actor.is_admin:  # a coach usually makes a group for themselves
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
) -> Response:
    can_write = svc.can_write()
    plans = PlanService(svc.session, svc.ctx, svc.perms)
    return page.render(  # type: ignore[no-any-return]
        "groups/group.html",
        show_plan=plans.can_read(),
        plan=plans.get(group, date.today()) if plans.can_read() else None,
        monday=monday_of(date.today()),
        status_code=422 if errors else 200,
        group=group,
        member_club=next((c for c in svc.clubs() if c.id == group.member_club_id), None),
        discipline=next(
            (d for d in svc.discipline_choices(group) if d.id == group.discipline_id), None
        ),
        coach=next((u for u in svc.coach_choices(group) if u.id == group.coach_user_id), None),
        today=date.today(),
        members=svc.members(group),
        candidates=svc.candidates(group) if can_write else [],
        slots=svc.slots([group], date.today()),
        weekdays=WEEKDAYS,
        can_write=can_write,
        can_open_athlete=svc.perms.can("athlete.core.read"),
        errors=errors,
        slot=slot,
    )


@web.get("/schedule/groups/{group_id}")
def group_page(group_id: str, page: PageDep, db: DbSession, ctx: ClubCtx, perms: Perms) -> Response:
    perms.require(f"{GROUP}.read")
    svc = GroupService(db, ctx, perms)
    return _group_page(page, svc, svc.get(group_id), {}, {})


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
        svc.update(group, raw, date.today())
    except ValidationFailed as exc:
        db.rollback()
        return _form(page, svc, group, raw, exc.errors)
    db.commit()
    return redirect(f"/schedule/groups/{group.id}", flash=("success", "groups.flash.saved"))


@web.post("/schedule/groups/{group_id}/members")
async def members_add(
    group_id: str, request: Request, db: DbSession, ctx: ClubCtx, perms: Perms
) -> Response:
    perms.require(f"{GROUP}.update")
    svc = GroupService(db, ctx, perms)
    group = svc.get(group_id)
    form = await request.form()
    back = f"/schedule/groups/{group.id}#members"
    try:
        svc.add_members(group, [str(v) for v in form.getlist("athlete_id")], date.today())
    except ValidationFailed as exc:
        db.rollback()
        return redirect(back, flash=("error", next(iter(exc.errors.values()))))
    db.commit()
    return redirect(back, flash=("success", "groups.flash.members_added"))


@web.post("/schedule/groups/{group_id}/members/{athlete_id}/remove")
def member_remove(
    group_id: str, athlete_id: str, db: DbSession, ctx: ClubCtx, perms: Perms
) -> Response:
    perms.require(f"{GROUP}.update")
    svc = GroupService(db, ctx, perms)
    group = svc.get(group_id)
    svc.remove_member(group, athlete_id, date.today())
    db.commit()
    return redirect(
        f"/schedule/groups/{group.id}#members", flash=("success", "groups.flash.member_removed")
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
        svc.add_slot(group, raw, date.today())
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
    svc.end_slot(group, slot_id, date.today())
    db.commit()
    return redirect(
        f"/schedule/groups/{group.id}#slots", flash=("success", "groups.flash.slot_removed")
    )


# ---- what the module adds to other pages ----------------------------------------------


def profile_context(session: Session, ctx: ClubContext, athlete: Athlete) -> dict[str, Any]:
    return {"groups": group_service(session, ctx).of_athlete(athlete, date.today())}


def home_today(session: Session, ctx: ClubContext) -> list[tuple[str, str | None]]:
    """Today's trainings by the schedule; each opens its marking sheet (or the schedule
    for those who do not mark attendance)."""
    svc = group_service(session, ctx)
    cells = svc.today(date.today())
    # Several member clubs may have a group of the same name: say whose it is.
    clubs = {c.id: c.label for c in svc.clubs()}
    if len({c.group.member_club_id for c in cells}) < 2:
        clubs = {}
    return [
        (
            f"{c.slot.starts_at} {c.group.name}"
            + (f" ({clubs[c.group.member_club_id]})" if c.group.member_club_id in clubs else ""),
            c.href or "/schedule",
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
    slots = svc.slots(groups, date.today())
    return [
        GroupOut(
            id=g.id,
            name=g.name,
            member_club_id=g.member_club_id,
            discipline_id=g.discipline_id,
            coach_user_id=g.coach_user_id,
            color=g.color,
            note=g.note,
            is_active=g.is_active,
            members=counts.get(g.id, 0),
            slots=[_slot_out(s) for s in slots if s.group_id == g.id],
        )
        for g in groups
    ]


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
    the coach or the note; ``is_active: false`` takes the group off the schedule."""
    perms.require(f"{GROUP}.update")
    svc = GroupService(db, ctx, perms)
    group = svc.update(svc.get(group_id), body.model_dump(exclude_unset=True), date.today())
    db.commit()
    return _out(svc, [group])[0]


@api.get("/groups/{group_id}/members", response_model=list[MemberOut])
def api_members(group_id: str, db: DbSession, ctx: ClubCtx, perms: Perms) -> list[MemberOut]:
    perms.require(f"{GROUP}.read")
    svc = GroupService(db, ctx, perms)
    return _members_out(svc, svc.get(group_id))


@api.post("/groups/{group_id}/members", response_model=list[MemberOut])
def api_members_add(
    group_id: str, body: MembersIn, db: DbSession, ctx: ClubCtx, perms: Perms
) -> list[MemberOut]:
    """Add active athletes of the group's member club; those already in it are skipped.
    Answers with the members of the group."""
    perms.require(f"{GROUP}.update")
    svc = GroupService(db, ctx, perms)
    group = svc.get(group_id)
    svc.add_members(group, body.athlete_ids, date.today())
    db.commit()
    return _members_out(svc, group)


@api.delete("/groups/{group_id}/members/{athlete_id}", status_code=204)
def api_member_remove(
    group_id: str, athlete_id: str, db: DbSession, ctx: ClubCtx, perms: Perms
) -> Response:
    """The athlete leaves the group today (nothing is deleted; needs the write level)."""
    perms.require(f"{GROUP}.update")
    svc = GroupService(db, ctx, perms)
    svc.remove_member(svc.get(group_id), athlete_id, date.today())
    db.commit()
    return Response(status_code=204)


@api.post("/groups/{group_id}/slots", response_model=SlotOut, status_code=201)
def api_slot_add(group_id: str, body: SlotIn, db: DbSession, ctx: ClubCtx, perms: Perms) -> SlotOut:
    perms.require(f"{GROUP}.update")
    svc = GroupService(db, ctx, perms)
    slot = svc.add_slot(svc.get(group_id), body.model_dump(mode="json"), date.today())
    db.commit()
    return _slot_out(slot)


@api.delete("/groups/{group_id}/slots/{slot_id}", status_code=204)
def api_slot_remove(
    group_id: str, slot_id: str, db: DbSession, ctx: ClubCtx, perms: Perms
) -> Response:
    """Take the slot off the schedule from today on; past weeks keep it (needs the
    write level)."""
    perms.require(f"{GROUP}.update")
    svc = GroupService(db, ctx, perms)
    svc.end_slot(svc.get(group_id), slot_id, date.today())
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
    of that week, default: today; ``mine``: only the groups the caller leads."""
    perms.require(f"{GROUP}.read")
    svc = GroupService(db, ctx, perms)
    today = date.today()
    if week is not None and not in_range(week):
        raise ValidationFailed({"week": "groups.error.week"})
    days = svc.week(
        monday_of(week or today), today=today, member_club_id=_club(svc, club), mine=mine
    )
    return [
        ScheduleCellOut(
            date=c.day,
            weekday=c.slot.weekday,
            starts_at=c.slot.starts_at,
            ends_at=c.slot.ends_at,
            place=c.slot.place,
            group_id=c.group.id,
            group_name=c.group.name,
            member_club_id=c.group.member_club_id,
            discipline_id=c.group.discipline_id,
            coach_user_id=c.group.coach_user_id,
            members=c.members,
            session_id=c.session_id,
            present=c.present,
        )
        for d in days
        for c in d.cells
    ]
