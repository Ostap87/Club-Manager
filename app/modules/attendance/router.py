"""Attendance web pages (fast marking, history, session detail) and JSON API."""

from __future__ import annotations

import json
from datetime import date
from typing import Any

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse, Response
from sqlalchemy import select

from app.core.auth.deps import AdminActor, ClubCtx, DbSession, Perms
from app.core.context import ClubContext
from app.core.errors import ValidationFailed
from app.core.rbac.permissions import Decision
from app.core.rbac.service import PermissionService
from app.core.tenancy import NotFound
from app.core.web.templating import Page, PageDep, redirect
from app.modules.athletes.models import Athlete
from app.modules.athletes.queries import scoped
from app.modules.attendance.models import AttendanceSession, MarkStatus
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
    STATUSES,
    AttendanceService,
    SaveResult,
    SessionFilter,
    counts_by_session,
    parse_date,
)

web = APIRouter(include_in_schema=False)
api = APIRouter(prefix="/attendance", tags=["attendance"])

STATUS_BADGE = {"present": "badge-success", "absent": "badge-danger", "excused": "badge-warning"}


def _toast(page: Page, response: Response, key: str, level: str = "success") -> Response:
    """Like ``Page.toast`` but ASCII-safe: HTTP header values must be latin-1, and the
    core helper dumps Cyrillic text unescaped (``ensure_ascii=False``)."""
    payload = {"toast": {"level": level, "message": page.t.gettext(key)}}
    response.headers["HX-Trigger"] = json.dumps(payload, ensure_ascii=True)
    return response


def _svc(db: Any, ctx: ClubContext, perms: PermissionService) -> AttendanceService:
    return AttendanceService(db, ctx, perms)


# ---- web: fast marking ----------------------------------------------------------------


def _sheet_context(
    svc: AttendanceService, request: Request, *, session_id: str | None = None
) -> dict[str, Any]:
    """Selection (club, date, discipline) + roster with current marks."""
    q = request.query_params
    today = date.today()
    clubs = list(svc.clubs())
    disciplines = list(svc.disciplines())
    existing: AttendanceSession | None = None
    sid = session_id or q.get("session")
    if sid:
        existing = svc.get(sid)
        club_id, day, discipline_id = (
            existing.member_club_id,
            existing.held_on,
            existing.discipline_id or "",
        )
    else:
        club_id = q.get("club") or (clubs[0].id if len(clubs) == 1 else "")
        day = parse_date(q.get("date")) or today
        discipline_id = q.get("discipline") or ""
        if club_id and club_id not in {c.id for c in clubs}:
            club_id = ""
        if club_id:
            existing = svc.find(club_id, day, discipline_id or None)
    athletes = svc.roster(club_id, discipline_id or None, existing) if club_id else []
    marks = {m.athlete_id: m.status for m in existing.marks} if existing else {}
    decision = svc.decision(existing)
    past = day < today
    return {
        "clubs": clubs,
        "disciplines": disciplines,
        "club_id": club_id,
        "day": day,
        "today": today,
        "discipline_id": discipline_id,
        "existing": existing,
        "athletes": athletes,
        "marks": {a.id: marks.get(a.id, "absent" if existing else "present") for a in athletes},
        "can_save": decision != Decision.DENY and day <= today,
        "will_propose": decision == Decision.PROPOSE and past,
        "statuses": STATUSES,
    }


@web.get("/attendance")
def mark_page(
    request: Request, page: PageDep, db: DbSession, ctx: ClubCtx, perms: Perms
) -> Response:
    perms.require(f"{ATTENDANCE}.read")
    svc = _svc(db, ctx, perms)
    return page.render("attendance/mark.html", **_sheet_context(svc, request))


def _form_payload(form: Any) -> dict[str, Any]:
    marks = {
        k.removeprefix("mark."): str(v)
        for k, v in form.multi_items()
        if k.startswith("mark.") and isinstance(v, str)
    }
    return {
        "member_club_id": str(form.get("member_club_id") or ""),
        "held_on": str(form.get("held_on") or ""),
        "discipline_id": str(form.get("discipline_id") or "") or None,
        "note": str(form.get("note") or ""),
        "marks": marks,
    }


@web.post("/attendance")
async def mark_save(
    request: Request, page: PageDep, db: DbSession, ctx: ClubCtx, perms: Perms
) -> Response:
    svc = _svc(db, ctx, perms)
    form = await request.form()
    existing = svc.get(str(form["session_id"])) if form.get("session_id") else None
    try:
        result = svc.save(_form_payload(form), existing, today=date.today())
    except ValidationFailed as exc:
        db.rollback()
        key = next(iter(exc.errors.values()))
        if page.is_htmx:
            return _toast(page, Response(status_code=204), key, "error")
        return redirect("/attendance", flash=("error", key))
    db.commit()
    key = "attendance.flash.proposed" if result.change else "attendance.flash.saved"
    level = "info" if result.change else "success"
    target = result.session.id if result.session else None
    if not page.is_htmx:
        url = f"/attendance?session={target}" if target else "/attendance"
        return redirect(url, flash=(level, key))
    response = (
        page.render("attendance/_sheet.html", **_sheet_context(svc, request, session_id=target))
        if target
        else Response(status_code=204)
    )
    return _toast(page, response, key, level)


# ---- web: history ---------------------------------------------------------------------


@web.get("/attendance/sessions")
def sessions_page(
    request: Request, page: PageDep, db: DbSession, ctx: ClubCtx, perms: Perms
) -> Response:
    perms.require(f"{ATTENDANCE}.read")
    svc = _svc(db, ctx, perms)
    f = SessionFilter.from_params(request.query_params)
    if f.deleted and not ctx.actor.is_admin:
        f.deleted = False
    items = list(svc.sessions(f))
    return page.render(
        "attendance/sessions.html",
        f=f,
        items=items,
        counts=counts_by_session(db, [s.id for s in items]),
        clubs={c.id: c for c in svc.clubs()},
        disciplines={d.id: d for d in svc.disciplines()},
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
    return page.render(
        "attendance/session.html",
        s=s,
        marks=marks,
        names=names,
        counts=counts_by_session(db, [s.id])[s.id],
        clubs={c.id: c for c in svc.clubs()},
        disciplines={d.id: d for d in svc.disciplines()},
        badge=STATUS_BADGE,
        can_edit=svc.decision(s) != Decision.DENY,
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
    svc.restore(s)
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
            )
            for m in s.marks
        ]
    return SessionOut(
        id=s.id,
        member_club_id=s.member_club_id,
        held_on=s.held_on,
        discipline_id=s.discipline_id,
        start_time=s.start_time,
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
    result = _svc(db, ctx, perms).save(raw, None, today=date.today())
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
    result = svc.save(raw, s, today=date.today())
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
    member_club_id: str,
    db: DbSession,
    ctx: ClubCtx,
    perms: Perms,
    held_on: date | None = None,
    discipline_id: str | None = None,
) -> RosterOut:
    perms.require(f"{ATTENDANCE}.read")
    svc = _svc(db, ctx, perms)
    if member_club_id not in {c.id for c in svc.clubs()}:
        raise NotFound(member_club_id)
    existing = svc.find(member_club_id, held_on or date.today(), discipline_id)
    marks = {m.athlete_id: m.status for m in existing.marks} if existing else {}
    return RosterOut(
        session_id=existing.id if existing else None,
        athletes=[
            RosterAthlete(
                id=a.id,
                name=a.full_name,
                status=MarkStatus(marks[a.id]) if a.id in marks else None,
            )
            for a in svc.roster(member_club_id, discipline_id, existing)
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
    st = _svc(db, ctx, perms).athlete_stats(athlete_id, date.today())
    return AthleteAttendanceOut(
        athlete_id=athlete_id,
        present=st.present,
        total=st.total,
        excused=st.excused,
        pct=st.pct,
        last_visit=st.last_visit,
    )
