"""Dashboard widget and athlete profile section of the attendance module."""

from __future__ import annotations

from datetime import date, timedelta
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.core.context import ClubContext
from app.core.rbac.service import PermissionService
from app.core.web.templating import visible_nav_items
from app.modules.athletes.models import Athlete, AthleteStatus
from app.modules.athletes.queries import scoped
from app.modules.athletes.service import CONTACTS
from app.modules.attendance.charts import bar_chart
from app.modules.attendance.models import AttendanceSession
from app.modules.attendance.service import AttendanceService, attended_since, club_scope, took_place

ABSENT_DAYS = 30


def _sessions_since(db: Session, ctx: ClubContext, since: date, until: date) -> int:
    stmt = (
        select(func.count())
        .select_from(AttendanceSession)
        .where(
            AttendanceSession.club_id == ctx.club_id,
            AttendanceSession.deleted_at.is_(None),
            took_place(),
            AttendanceSession.held_on >= since,
            AttendanceSession.held_on <= until,
        )
    )
    cond = club_scope(ctx)
    if cond is not None:
        stmt = stmt.where(cond)
    return int(db.scalar(stmt) or 0)


def absent_athletes(db: Session, ctx: ClubContext, today: date, days: int = ABSENT_DAYS) -> Any:
    """Active athletes (coach scope) without a present mark in the last ``days`` days."""
    since = today - timedelta(days=days)
    return scoped(
        select(Athlete).where(
            Athlete.club_id == ctx.club_id,
            Athlete.deleted_at.is_(None),
            Athlete.status == AthleteStatus.ACTIVE.value,
            Athlete.id.not_in(attended_since(ctx.club_id, since)),
        ),
        ctx,
    )


def overview(db: Session, ctx: ClubContext) -> dict[str, Any]:
    today = ctx.today()
    week_start = today - timedelta(days=today.weekday())
    absent = absent_athletes(db, ctx, today)
    count = int(db.scalar(select(func.count()).select_from(absent.subquery())) or 0)
    # The list is a report: who may not open reports sees the number without a link.
    perms = PermissionService(db, ctx.actor)
    reports = bool(visible_nav_items(db, ctx.actor, perms, only="/reports"))
    return {
        "today": _sessions_since(db, ctx, today, today),
        "week": _sessions_since(db, ctx, week_start, today),
        "absent": count,
        "absent_days": ABSENT_DAYS,
        "absent_list": reports,
        "date": today.isoformat(),
        "week_start": week_start.isoformat(),
    }


def profile(db: Session, ctx: ClubContext, athlete: Athlete) -> dict[str, Any]:
    svc = AttendanceService(db, ctx, PermissionService(db, ctx.actor))
    today = ctx.today()
    stats = svc.athlete_stats(athlete.id, today)
    return {
        "stats": stats,
        "chart": bar_chart(stats.months),
        "recent": svc.recent_sessions(athlete.id, 6),
        # The athlete's QR card, for those who may also read contacts (it names the person).
        "code_href": f"/attendance/codes/{athlete.id}" if svc.perms.can_read(CONTACTS) else "",
    }


def sessions_today(db: Session, ctx: ClubContext) -> int:
    """Trainings recorded today in the member clubs the user works with (home page)."""
    today = ctx.today()
    return _sessions_since(db, ctx, today, today)
