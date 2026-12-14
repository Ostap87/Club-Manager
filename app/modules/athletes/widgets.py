"""Dashboard widgets contributed by the athletes module."""

from __future__ import annotations

from datetime import date
from typing import Any

from sqlalchemy import extract, func, or_, select
from sqlalchemy.orm import Session

from app.core.context import ClubContext
from app.modules.athletes.models import Athlete, AthleteStatus
from app.modules.athletes.queries import minor_cond, scoped


def _base(ctx: ClubContext) -> Any:
    return scoped(
        select(func.count())
        .select_from(Athlete)
        .where(Athlete.club_id == ctx.club_id, Athlete.deleted_at.is_(None)),
        ctx,
    )


def roster(db: Session, ctx: ClubContext) -> dict[str, Any]:
    today = date.today()
    active = _base(ctx).where(Athlete.status == AthleteStatus.ACTIVE.value)
    minors = int(db.scalar(active.where(minor_cond(today))) or 0)
    total_active = int(db.scalar(active) or 0)
    return {
        "active": total_active,
        "minors": minors,
        "adults": total_active - minors,
        "total": int(db.scalar(_base(ctx)) or 0),
        "minor_pct": round(100 * minors / total_active) if total_active else 0,
    }


def attention(db: Session, ctx: ClubContext) -> dict[str, Any]:
    today = date.today()
    minors = _base(ctx).where(Athlete.status != AthleteStatus.LEFT.value, minor_cond(today))
    no_consent = int(db.scalar(minors.where(Athlete.consent_given.is_(False))) or 0)
    no_emergency = int(
        db.scalar(
            minors.where((Athlete.emergency_phone.is_(None)) | (Athlete.emergency_name.is_(None)))
        )
        or 0
    )
    no_photo = int(
        db.scalar(
            _base(ctx).where(
                Athlete.status == AthleteStatus.ACTIVE.value, Athlete.photo_key.is_(None)
            )
        )
        or 0
    )
    return {"no_consent": no_consent, "no_emergency": no_emergency, "no_photo": no_photo}


def birthdays_today(db: Session, ctx: ClubContext) -> list[tuple[str, str | None]]:
    """Active athletes whose birthday is today, with the age they turn (home page).
    Those born on 29 February celebrate on the 28th in a common year."""
    today = date.today()
    on_day = (extract("month", Athlete.birth_date) == today.month) & (
        extract("day", Athlete.birth_date) == today.day
    )
    leap_year = today.year % 4 == 0 and (today.year % 100 != 0 or today.year % 400 == 0)
    if (today.month, today.day) == (2, 28) and not leap_year:
        on_day = or_(
            on_day,
            (extract("month", Athlete.birth_date) == 2)
            & (extract("day", Athlete.birth_date) == 29),
        )
    stmt = scoped(
        select(Athlete)
        .where(
            Athlete.club_id == ctx.club_id,
            Athlete.deleted_at.is_(None),
            Athlete.status == AthleteStatus.ACTIVE.value,
            Athlete.birth_date.is_not(None),
            on_day,
        )
        .order_by(Athlete.sort_name),
        ctx,
    )
    return [
        (f"{a.short_name} ({today.year - a.birth_date.year})", f"/athletes/{a.id}")
        for a in db.scalars(stmt)
    ]
