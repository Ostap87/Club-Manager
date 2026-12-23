"""Attendance figures of a month, read from the attendance tables without changing them.

Imported only while the attendance module is installed and switched on. Reads the stable
columns only: the day of a training, the member club, the status of a mark, the athlete.
"""

from __future__ import annotations

from datetime import date
from typing import Any

from sqlalchemy import Select, func, select
from sqlalchemy.orm import Session

from app.core.context import ClubContext
from app.core.rbac.service import PermissionService
from app.core.tenancy import TenantRepository
from app.modules.athletes.models import Athlete
from app.modules.athletes.models import member_club_coach as mcc
from app.modules.athletes.queries import live_clubs, scoped
from app.modules.athletes.service import CORE
from app.modules.attendance.models import AttendanceMark, AttendanceSession, MarkStatus
from app.modules.attendance.service import ATTENDANCE, took_place
from app.modules.summary.extensions import SectionData
from app.modules.summary.service import add_months, figure

TOP = 5


class _Sessions(TenantRepository[AttendanceSession]):
    model = AttendanceSession


def _sessions(session: Session, ctx: ClubContext, first: date) -> Select[Any]:
    """The trainings of the month the viewer may see: a coach, those of his clubs."""
    stmt = (
        _Sessions(session, ctx)
        .query()
        .where(
            AttendanceSession.held_on >= first,
            AttendanceSession.held_on < add_months(first, 1),
            took_place(),
        )
    )
    if not ctx.actor.is_admin:
        assigned = select(mcc.c.member_club_id).where(
            mcc.c.user_id == ctx.actor.user_id, mcc.c.member_club_id.in_(live_clubs())
        )
        stmt = stmt.where(AttendanceSession.member_club_id.in_(assigned))
    return stmt


def _present(session: Session, ctx: ClubContext, first: date) -> Select[Any]:
    """Marks «присутній» of those trainings, of athletes the viewer may see."""
    ids = _sessions(session, ctx, first).with_only_columns(AttendanceSession.id)
    stmt = (
        select(AttendanceMark.athlete_id)
        .join(Athlete, Athlete.id == AttendanceMark.athlete_id)
        .where(
            AttendanceMark.club_id == ctx.club_id,
            AttendanceMark.deleted_at.is_(None),
            AttendanceMark.status == MarkStatus.PRESENT.value,
            AttendanceMark.session_id.in_(ids),
            Athlete.club_id == ctx.club_id,
            Athlete.deleted_at.is_(None),
        )
    )
    return scoped(stmt, ctx)


def _count(session: Session, stmt: Select[Any]) -> int:
    return int(session.scalar(select(func.count()).select_from(stmt.subquery())) or 0)


def build(session: Session, ctx: ClubContext, first: date) -> SectionData | None:
    perms = PermissionService(session, ctx.actor)
    if not perms.can_read(ATTENDANCE):
        return None
    before = add_months(first, -1)
    trainings = _count(session, _sessions(session, ctx, first))
    trainings_before = _count(session, _sessions(session, ctx, before))
    if not trainings and not trainings_before:
        return None
    present = _count(session, _present(session, ctx, first))
    present_before = _count(session, _present(session, ctx, before))
    marks = _present(session, ctx, first).subquery()
    top_rows = session.execute(
        select(Athlete.id, Athlete.last_name, Athlete.first_name, func.count().label("n"))
        .join(marks, marks.c.athlete_id == Athlete.id)
        .group_by(Athlete.id, Athlete.last_name, Athlete.first_name)
        .order_by(func.count().desc(), Athlete.last_name, Athlete.first_name, Athlete.id)
        .limit(TOP)
    ).all()
    may_open = perms.can_read(CORE)
    return {
        "trainings": figure(trainings, trainings_before),
        "present": figure(present, present_before),
        "average": _average(present, trainings),
        "average_previous": _average(present_before, trainings_before),
        "top": [
            {
                "athlete_id": a_id,
                "name": f"{last} {first_name}".strip(),
                "count": int(n),
                "link": f"/athletes/{a_id}" if may_open else None,
            }
            for a_id, last, first_name, n in top_rows
        ],
    }


def _average(present: int, trainings: int) -> str:
    """Present marks per training, one decimal with a comma (W-20)."""
    if not trainings:
        return "0"
    value = round(present / trainings, 1)
    return f"{value:.1f}".replace(".", ",").removesuffix(",0")
