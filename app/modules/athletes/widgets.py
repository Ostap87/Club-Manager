"""Dashboard widgets contributed by the athletes module."""

from __future__ import annotations

from datetime import date
from typing import Any

from sqlalchemy import func, select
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
