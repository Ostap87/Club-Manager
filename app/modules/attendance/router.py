"""Attendance: the journal, the page of a recorded training and the JSON API. The marking
pages are in ``sheet_routes``."""

from __future__ import annotations

from datetime import date, time
from typing import Any

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse, Response
from sqlalchemy import select

from app.core.auth.deps import AdminActor, ClubCtx, DbSession, Perms
from app.core.context import ClubContext
from app.core.errors import ValidationFailed
from app.core.filters import QUICK, Field, FilterBar, Option, multi_params
from app.core.rbac.permissions import Decision
from app.core.rbac.service import PermissionService
from app.core.tenancy import NotFound
from app.core.web.templating import Page, PageDep, redirect
from app.modules.athletes.disciplines import expand_ids
from app.modules.athletes.filters import club_field, people_bar
from app.modules.athletes.models import Athlete
from app.modules.athletes.queries import scoped
from app.modules.attendance.extensions import SourceName
from app.modules.attendance.marking import DAY, JOURNAL, tabs
from app.modules.attendance.models import MARK_SOURCE_QR, AttendanceSession, MarkStatus
from app.modules.attendance.schemas import (
    AthleteAttendanceOut,
    MarkOut,
    ProposalOut,
    RosterAthlete,
    RosterOut,
    SessionIn,
    SessionOut,
    SessionPatch,
)
from app.modules.attendance.service import (
    ATTENDANCE,
    EARLY,
    AttendanceService,
    SaveResult,
    SessionFilter,
    counts_by_session,
    parse_date,
    too_early,
    training_closed,
)
from app.modules.attendance.sheet_routes import api as sheet_api
from app.modules.attendance.sheet_routes import refused
from app.modules.attendance.sheet_routes import web as sheet_web

web = APIRouter(include_in_schema=False)
api = APIRouter(prefix="/attendance", tags=["attendance"])

STATUS_BADGE = {"present": "badge-success", "absent": "badge-danger", "excused": "badge-warning"}


def _svc(db: Any, ctx: ClubContext, perms: PermissionService) -> AttendanceService:
    return AttendanceService(db, ctx, perms)


# ---- web: several marks at once ---------------------------------------------------------


def _form_payload(form: Any) -> dict[str, Any]:
    marks = {
        k.removeprefix("mark."): str(v)
        for k, v in form.multi_items()
        if k.startswith("mark.") and isinstance(v, str) and v
    }
    return {
        "member_club_id": str(form.get("member_club_id") or ""),
        "held_on": str(form.get("held_on") or ""),
        "discipline_id": str(form.get("discipline_id") or "") or None,
        "start_time": str(form.get("start_time") or "") or None,
        "source": str(form.get("source") or "") or None,
        "marks": marks,
        **({"note": str(form["note"])} if "note" in form else {}),
    }


@web.post("/attendance")
async def mark_save(
    request: Request, page: PageDep, db: DbSession, ctx: ClubCtx, perms: Perms
) -> Response:
    """The marks chosen on the page and sent together: a past day of a coach whose changes
    go for approval. Whoever has no mark is not in the form and gets none."""
    svc = _svc(db, ctx, perms)
    form = await request.form()
    existing = svc.get(str(form["session_id"])) if form.get("session_id") else None
    day = parse_date(form.get("held_on"))
    back = f"{DAY}?date={day.isoformat()}" if day else DAY
    try:
        result = svc.save(_form_payload(form), existing, today=ctx.today())
    except ValidationFailed as exc:
        return refused(page, db, exc, back)
    db.commit()
    if result.change is not None:
        return redirect(back, flash=("info", "attendance.flash.proposed"))
    assert result.session is not None
    return redirect(
        f"/attendance?session={result.session.id}", flash=("success", "attendance.flash.saved")
    )


# ---- web: history ---------------------------------------------------------------------


def _journal_fields(
    svc: AttendanceService, page: Page, params: dict[str, list[str]]
) -> tuple[list[Field], dict[str, SourceName]]:
    """What the journal is filtered by, and the names of the viewer's groups in it."""
    text = page.t.gettext
    coaches, groups = svc.journal_choices()
    me = svc.ctx.actor.user_id
    fields = club_field(svc.clubs(), page.t, params)
    if groups:
        options = tuple(Option(k, g.label) for k, g in groups.items())
        label = text("attendance.field.source")
        fields.append(Field("group", label, "choice", options, place=QUICK))
    dates = text("attendance.filter.dates")
    fields.append(
        Field("dates", dates, "dates", place="training", ends=("from", "to"), chip="{value}")
    )
    if disciplines := tuple(Option(d.id, d.name, d.color) for d in svc.disciplines()):
        label = text("attendance.field.discipline_id")
        fields.append(Field("discipline", label, "multi", disciplines, place="training"))
    if coaches:
        options = tuple(Option(u.id, u.display_name) for u in coaches)
        label = text("attendance.field.coach_user_id")
        fields.append(Field("coach", label, "multi", options, place="training"))
    if me in {u.id for u in coaches} or any(g.own for g in groups.values()):
        only = (Option("1", text("attendance.filter.mine_only")),)
        label = text("attendance.filter.mine")
        fields.append(Field("mine", label, "choice", only, place="training", chip="{value}"))
    return fields, groups


@web.get("/attendance/sessions")
def sessions_page(
    request: Request, page: PageDep, db: DbSession, ctx: ClubCtx, perms: Perms
) -> Response:
    perms.require(f"{ATTENDANCE}.read")
    svc = _svc(db, ctx, perms)
    params = multi_params(request.query_params.multi_items())
    deleted = ctx.actor.is_admin and request.query_params.get("deleted") == "1"
    fields, groups = _journal_fields(svc, page, params)
    # The search line is of the athletes; the other filters are of the training.
    people = people_bar(
        db,
        ctx,
        perms,
        page.t,
        request,
        "journal",
        JOURNAL,
        fields,
        keep=[("deleted", "1" if deleted else "")],
        filters_of_people=False,
    )
    bar: FilterBar = people.bar
    first, last = bar.days("dates")
    rows = svc.journal(
        SessionFilter(
            member_club_id=bar.one("club"),
            date_from=first,
            date_to=last,
            deleted=deleted,
            disciplines=expand_ids(db, ctx, bar.many("discipline")),
            coaches=bar.many("coach"),
            source=bar.one("group"),
            mine=[k for k, g in groups.items() if g.own] if bar.one("mine") else None,
            athletes=people.ids,
        )
    )
    pager = people.paginate(rows)
    items = list(pager.rows)
    return page.render(
        "attendance/sessions.html",
        tabs=tabs(db, ctx),
        tab="journal",
        bar=bar,
        total=pager.total,
        deleted=deleted,
        items=items,
        pager=pager,
        groups=groups,
        counts=counts_by_session(db, [s.id for s in items]),
        clubs={c.id: c for c in svc.clubs()},
        disciplines={d.id: d for d in svc.disciplines()},
        # Same rule as the sheet's save button: a "propose" coach still marks.
        can_mark=svc.decision(None) != Decision.DENY,
    )


@web.get("/attendance/sessions/{session_id}")
def session_page(
    session_id: str, page: PageDep, db: DbSession, ctx: ClubCtx, perms: Perms
) -> Response:
    perms.require(f"{ATTENDANCE}.read")
    svc = _svc(db, ctx, perms)
    s = svc.get(session_id, include_deleted=ctx.actor.is_admin)
    names = {
        a.id: a
        for a in db.scalars(select(Athlete).where(Athlete.id.in_([m.athlete_id for m in s.marks])))
    }
    marks = sorted(
        s.marks, key=lambda m: names[m.athlete_id].sort_name if m.athlete_id in names else ""
    )
    listed = svc.source_roster(s.source, s.held_on)
    return page.render(
        "attendance/session.html",
        source_label=listed.label if listed else "",
        source_color=listed.color if listed else "slate",
        s=s,
        marks=marks,
        names=names,
        counts=counts_by_session(db, [s.id])[s.id],
        clubs={c.id: c for c in svc.clubs()},
        disciplines={d.id: d for d in svc.disciplines()},
        badge=STATUS_BADGE,
        qr_source=MARK_SOURCE_QR,
        can_edit=svc.decision(s) != Decision.DENY,
        # Deleting is the administrator's (the route asks for one); restoring also needs
        # the trash right, as the trash does (``may_restore``).
        can_delete=ctx.actor.is_admin and s.deleted_at is None,
        can_restore=ctx.actor.is_admin and s.deleted_at is not None and page.may_restore(),
    )


@web.post("/attendance/sessions/{session_id}/delete")
def session_delete(
    session_id: str, _admin: AdminActor, db: DbSession, ctx: ClubCtx, perms: Perms
) -> Response:
    svc = _svc(db, ctx, perms)
    svc.delete(svc.get(session_id))
    db.commit()
    return redirect("/attendance/sessions", flash=("success", "attendance.flash.deleted"))


@web.post("/attendance/sessions/{session_id}/restore")
def session_restore(
    session_id: str, _admin: AdminActor, db: DbSession, ctx: ClubCtx, perms: Perms
) -> Response:
    svc = _svc(db, ctx, perms)
    s = svc.get(session_id, include_deleted=True)
    try:
        svc.restore(s)
    except ValidationFailed as exc:
        db.rollback()
        return redirect(
            f"/attendance/sessions/{session_id}",
            flash=("error", exc.errors.get("_", "common.error")),
        )
    db.commit()
    return redirect(f"/attendance/sessions/{s.id}", flash=("success", "attendance.flash.restored"))


# ---- JSON API -------------------------------------------------------------------------


def _out(db: Any, s: AttendanceSession, *, with_marks: bool = False) -> SessionOut:
    counts = counts_by_session(db, [s.id])[s.id]
    marks = None
    if with_marks:
        names = {
            a.id: a.full_name
            for a in db.scalars(
                select(Athlete).where(Athlete.id.in_([m.athlete_id for m in s.marks]))
            )
        }
        marks = [
            MarkOut(
                athlete_id=m.athlete_id,
                athlete_name=names.get(m.athlete_id, ""),
                status=MarkStatus(m.status),
                source=m.source,
            )
            for m in s.marks
        ]
    return SessionOut(
        id=s.id,
        member_club_id=s.member_club_id,
        held_on=s.held_on,
        discipline_id=s.discipline_id,
        start_time=s.start_time,
        source=s.source,
        coach_user_id=s.coach_user_id,
        note=s.note,
        present=counts["present"],
        absent=counts["absent"],
        excused=counts["excused"],
        deleted=s.deleted_at is not None,
        marks=marks,
    )


def _api_result(db: Any, result: SaveResult) -> Response:
    if result.change is not None:
        return JSONResponse(ProposalOut(change_id=result.change.id).model_dump(), 202)
    assert result.session is not None
    body = _out(db, result.session, with_marks=True).model_dump(mode="json")
    return JSONResponse(body, 201 if result.created else 200)


@api.get("/sessions", response_model=list[SessionOut])
def api_sessions(request: Request, db: DbSession, ctx: ClubCtx, perms: Perms) -> list[SessionOut]:
    perms.require(f"{ATTENDANCE}.read")
    f = SessionFilter.from_params(request.query_params)
    if f.deleted and not ctx.actor.is_admin:
        f.deleted = False
    return [_out(db, s) for s in _svc(db, ctx, perms).sessions(f)]


@api.get("/sessions/{session_id}", response_model=SessionOut)
def api_session(session_id: str, db: DbSession, ctx: ClubCtx, perms: Perms) -> SessionOut:
    perms.require(f"{ATTENDANCE}.read")
    s = _svc(db, ctx, perms).get(session_id, include_deleted=ctx.actor.is_admin)
    return _out(db, s, with_marks=True)


@api.post(
    "/sessions",
    status_code=201,
    response_model=SessionOut,
    responses={200: {"model": SessionOut}, 202: {"model": ProposalOut}},
)
def api_create(body: SessionIn, db: DbSession, ctx: ClubCtx, perms: Perms) -> Response:
    """Record a session. Marking the same club, date, discipline and time again
    re-opens (updates) the existing session and answers 200."""
    raw = body.model_dump(mode="json")
    raw["marks"] = {m["athlete_id"]: m["status"] for m in raw["marks"]}
    result = _svc(db, ctx, perms).save(raw, None, today=ctx.today())
    db.commit()
    return _api_result(db, result)


@api.patch(
    "/sessions/{session_id}",
    response_model=SessionOut,
    responses={202: {"model": ProposalOut}},
)
def api_update(
    session_id: str, body: SessionPatch, db: DbSession, ctx: ClubCtx, perms: Perms
) -> Response:
    svc = _svc(db, ctx, perms)
    s = svc.get(session_id)
    raw = body.model_dump(mode="json", exclude_unset=True)
    raw["marks"] = {m["athlete_id"]: m["status"] for m in raw.get("marks", [])}
    result = svc.save(raw, s, today=ctx.today())
    db.commit()
    return _api_result(db, result)


@api.delete("/sessions/{session_id}", status_code=204)
def api_delete(session_id: str, db: DbSession, ctx: ClubCtx, perms: Perms) -> Response:
    perms.require(f"{ATTENDANCE}.delete")
    svc = _svc(db, ctx, perms)
    svc.delete(svc.get(session_id))
    db.commit()
    return Response(status_code=204)


@api.post("/sessions/{session_id}/restore", response_model=SessionOut)
def api_restore(session_id: str, db: DbSession, ctx: ClubCtx, perms: Perms) -> SessionOut:
    perms.require(f"{ATTENDANCE}.restore")
    svc = _svc(db, ctx, perms)
    s = svc.get(session_id, include_deleted=True)
    svc.restore(s)
    db.commit()
    return _out(db, s, with_marks=True)


@api.get("/roster", response_model=RosterOut)
def api_roster(
    db: DbSession,
    ctx: ClubCtx,
    perms: Perms,
    member_club_id: str | None = None,
    held_on: date | None = None,
    discipline_id: str | None = None,
    start_time: time | None = None,
    source: str | None = None,
) -> RosterOut:
    """Who is on the sheet. ``source`` (for example ``group:<id>``) asks for the roster
    of a training group; it then decides the club and the discipline, and
    ``member_club_id`` is not needed."""
    perms.require(f"{ATTENDANCE}.read")
    svc = _svc(db, ctx, perms)
    day = held_on or ctx.today()
    if too_early(day):
        raise ValidationFailed({"held_on": EARLY})
    listed = svc.source_roster(source, day)
    if source and listed is None:
        raise NotFound(source)
    if listed is not None:
        member_club_id, discipline_id = listed.member_club_id, listed.discipline_id
    if not member_club_id:
        raise ValidationFailed({"member_club_id": "attendance.error.club"})
    if member_club_id not in {c.id for c in svc.clubs()}:
        raise NotFound(member_club_id)
    existing = svc.find(member_club_id, day, discipline_id, start_time, source)
    if existing is not None:
        discipline_id = existing.discipline_id
    only = svc.only_of(source, listed)
    marks = {m.athlete_id: m.status for m in existing.marks} if existing else {}
    closed = training_closed(db, ctx, source, day, start_time)
    return RosterOut(
        closed=None if closed is None else "moved" if closed.moved else "cancelled",
        session_id=existing.id if existing else None,
        athletes=[
            RosterAthlete(
                id=a.id,
                name=a.full_name,
                status=MarkStatus(marks[a.id]) if a.id in marks else None,
            )
            for a in svc.roster(member_club_id, discipline_id, existing, only)
        ],
    )


@api.get("/athletes/{athlete_id}", response_model=AthleteAttendanceOut)
def api_athlete(athlete_id: str, db: DbSession, ctx: ClubCtx, perms: Perms) -> AthleteAttendanceOut:
    perms.require(f"{ATTENDANCE}.read")
    visible = db.scalar(
        scoped(
            select(Athlete.id).where(
                Athlete.club_id == ctx.club_id,
                Athlete.deleted_at.is_(None),
                Athlete.id == athlete_id,
            ),
            ctx,
        )
    )
    if visible is None:
        raise NotFound(athlete_id)
    st = _svc(db, ctx, perms).athlete_stats(athlete_id, ctx.today())
    return AthleteAttendanceOut(
        athlete_id=athlete_id,
        present=st.present,
        total=st.total,
        excused=st.excused,
        pct=st.pct,
        last_visit=st.last_visit,
    )


web.include_router(sheet_web)
api.include_router(sheet_api)
