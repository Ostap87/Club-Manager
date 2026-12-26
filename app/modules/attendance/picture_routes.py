"""How one athlete has been coming (``picture``): the pages and the API for the staff and
for the cabinet. The page answers HTMX with the picture alone, so its switches change it in
place; without scripts they lead to a page of its own."""

from __future__ import annotations

from datetime import date
from typing import Any, Literal

from fastapi import Depends, HTTPException, Request
from fastapi.responses import Response
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.auth.deps import ClubCtx, DbSession, Perms
from app.core.context import ClubContext
from app.core.models import Role
from app.core.tenancy import NotFound
from app.core.web.release import APIRouter
from app.core.web.templating import Page, PageDep, redirect
from app.modules.athletes.models import Athlete
from app.modules.athletes.queries import scoped
from app.modules.attendance.picture import PAUSED, Picture, ask, picture
from app.modules.attendance.schemas import AthleteAttendanceOut, DayOut
from app.modules.attendance.service import ATTENDANCE
from app.modules.portal.pages import choose
from app.modules.portal.service import PortalService, cabinets_on

web = APIRouter(include_in_schema=False)
api = APIRouter()
# The cabinet's address is not under /attendance.
my_api = APIRouter(tags=["attendance"])


def _cabinets_open(db: DbSession, ctx: ClubCtx) -> None:
    if not cabinets_on(db, ctx.club_id):
        raise HTTPException(status_code=404)


CABINET = [Depends(_cabinets_open)]
Period = Literal["month", "quarter", "season", "year"]


def _visible(db: Session, ctx: ClubContext, athlete_id: str, *, deleted: bool = False) -> Athlete:
    stmt = select(Athlete).where(Athlete.club_id == ctx.club_id, Athlete.id == athlete_id)
    if not deleted:
        stmt = stmt.where(Athlete.deleted_at.is_(None))
    athlete = db.scalar(scoped(stmt, ctx))
    if athlete is None:
        raise NotFound(athlete_id)
    return athlete


def _render(page: Page, found: Picture, base: str, **extra: Any) -> Response:
    template = "attendance/_picture.html" if page.is_htmx else "attendance/athlete.html"
    response: Response = page.render(template, picture=found, base=base, **extra)
    # One address, two answers: a page kept by the browser must not come back as the piece.
    response.headers["Vary"] = "HX-Request"
    response.headers["Cache-Control"] = "no-store"
    return response


@web.get("/attendance/athletes/{athlete_id}")
def athlete_picture(
    athlete_id: str, request: Request, page: PageDep, db: DbSession, ctx: ClubCtx, perms: Perms
) -> Response:
    perms.require(f"{ATTENDANCE}.read")
    # An administrator opens the profile of a deleted athlete too.
    athlete = _visible(db, ctx, athlete_id, deleted=ctx.actor.is_admin)
    found = picture(db, ctx.club_id, athlete.id, ask(request.query_params, ctx.today()), ctx)
    back = f"/athletes/{athlete.id}?tab=training"
    return _render(page, found, f"/attendance/athletes/{athlete.id}", athlete=athlete, back=back)


@web.get("/my/attendance", dependencies=CABINET)
def my_attendance(
    request: Request, page: PageDep, db: DbSession, ctx: ClubCtx, a: str = ""
) -> Response:
    if ctx.actor.role != Role.ATHLETE:
        return redirect("/attendance")
    mine = PortalService(db, ctx).mine(ctx.today())
    current = choose(page, mine, a)
    if current is None:
        return redirect("/my")
    athlete = current.athlete
    found = picture(db, ctx.club_id, athlete.id, ask(request.query_params, ctx.today()), None)
    back = f"/my/training?a={athlete.id}"
    return _render(
        page, found, f"/my/attendance?a={athlete.id}", athlete=athlete, back=back, mine=mine
    )


def _out(athlete_id: str, p: Picture) -> AthleteAttendanceOut:
    f = p.figures
    return AthleteAttendanceOut(
        athlete_id=athlete_id,
        period=p.q.period,
        first=p.q.first,
        last=p.q.last,
        present=f.attended,
        total=f.counted,
        excused=f.excused,
        not_counted=f.paused,
        pct=f.pct,
        trainings=f.trainings,
        private=f.private,
        last_visit=p.last_visit,
        days=[
            DayOut(
                date=d.on,
                status="not_counted" if d.status == PAUSED else d.status,  # type: ignore[arg-type]
                trainings=d.trainings,
                private=d.private,
            )
            for d in p.days.values()
        ],
    )


def _asked(period: str, first: date | None, last: date | None) -> dict[str, str]:
    return {
        "view": "numbers",
        "period": "dates" if first or last else period,
        "from": first.isoformat() if first else "",
        "to": last.isoformat() if last else "",
    }


@api.get("/athletes/{athlete_id}", response_model=AthleteAttendanceOut)
def api_athlete(
    athlete_id: str,
    db: DbSession,
    ctx: ClubCtx,
    perms: Perms,
    period: Period = "quarter",
    first: date | None = None,
    last: date | None = None,
) -> AthleteAttendanceOut:
    """How the athlete has been coming: `period` is month, quarter, season (from 1 September)
    or year; `first` and `last` choose the days instead (three years at most)."""
    perms.require(f"{ATTENDANCE}.read")
    athlete = _visible(db, ctx, athlete_id)
    q = ask(_asked(period, first, last), ctx.today())
    return _out(athlete.id, picture(db, ctx.club_id, athlete.id, q, ctx))


@my_api.get(
    "/my/athletes/{athlete_id}/attendance",
    response_model=AthleteAttendanceOut,
    dependencies=CABINET,
)
def api_my_attendance(
    athlete_id: str,
    db: DbSession,
    ctx: ClubCtx,
    period: Period = "quarter",
    first: date | None = None,
    last: date | None = None,
) -> AthleteAttendanceOut:
    """The same for the signed-in account's own athlete."""
    athlete = PortalService(db, ctx).my_athlete(athlete_id, ctx.today()).athlete
    q = ask(_asked(period, first, last), ctx.today())
    return _out(athlete.id, picture(db, ctx.club_id, athlete.id, q, None))
