"""Demo tags on a few athletes."""

from __future__ import annotations

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.context import ClubContext
from app.modules.athletes.models import Athlete, AthleteStatus
from app.modules.tags.models import Tag, TagLink

# name, colour, every n-th athlete
DEMO = (("Збірна клубу", "violet", 4), ("Новачок", "emerald", 5), ("Потрібна форма", "amber", 7))


def seed(db: Session, ctx: ClubContext, count: int) -> None:
    if db.scalar(select(Tag.id).where(Tag.club_id == ctx.club_id).limit(1)):
        return
    ids = db.scalars(
        select(Athlete.id)
        .where(
            Athlete.club_id == ctx.club_id,
            Athlete.deleted_at.is_(None),
            Athlete.status == AthleteStatus.ACTIVE.value,
        )
        .order_by(Athlete.sort_name)
    ).all()
    for index, (name, color, step) in enumerate(DEMO, start=1):
        tag = Tag(club_id=ctx.club_id, name=name, color=color, sort_order=index * 10)
        db.add(tag)
        db.flush()
        for athlete_id in ids[index::step]:
            db.add(TagLink(club_id=ctx.club_id, athlete_id=athlete_id, tag_id=tag.id))
    db.flush()
