"""Demo restrictions: one athlete who does not train and one with limits."""

from __future__ import annotations

from datetime import date, timedelta

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.context import ClubContext
from app.modules.athletes.models import Athlete, AthleteStatus
from app.modules.restrictions.models import Restriction

DEMO = (
    ("Розтягнення зв'язок коліна", "no_training", 6, 12, "Без тренувань до огляду лікаря."),
    ("Після застуди", "limited", 3, 5, "Без спарингів і роботи на витривалість."),
)


def seed(db: Session, ctx: ClubContext, count: int) -> None:
    if db.scalar(select(Restriction.id).where(Restriction.club_id == ctx.club_id).limit(1)):
        return
    athletes = db.scalars(
        select(Athlete)
        .where(
            Athlete.club_id == ctx.club_id,
            Athlete.deleted_at.is_(None),
            Athlete.status == AthleteStatus.ACTIVE.value,
        )
        .order_by(Athlete.sort_name)
        .limit(len(DEMO))
    ).all()
    today = date.today()
    for a, (title, level, ago, more, note) in zip(athletes, DEMO, strict=False):
        db.add(
            Restriction(
                club_id=ctx.club_id,
                athlete_id=a.id,
                title=title,
                level=level,
                since=today - timedelta(days=ago),
                until=today + timedelta(days=more),
                note=note,
            )
        )
