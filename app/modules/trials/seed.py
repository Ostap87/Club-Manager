"""Demo trials: a request from the public form, a trial that took place and a no-show."""

from __future__ import annotations

from datetime import timedelta

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.context import ClubContext
from app.modules.athletes.models import Athlete, AthleteStatus
from app.modules.trials.models import Trial, TrialSource, TrialStatus

# (source, status, first contact days ago, trial day from the first contact, note)
DEMO = (
    (TrialSource.PUBLIC_FORM, TrialStatus.REQUESTED, 1, 3, "Хоче спробувати вечірню групу."),
    (TrialSource.STAFF, TrialStatus.ATTENDED, 12, 2, None),
    (TrialSource.STAFF, TrialStatus.NO_SHOW, 20, 4, "Не відповідає на дзвінки."),
)


def seed(db: Session, ctx: ClubContext, count: int) -> None:
    if db.scalar(select(Trial.id).where(Trial.club_id == ctx.club_id).limit(1)):
        return
    athletes = db.scalars(
        select(Athlete)
        .where(
            Athlete.club_id == ctx.club_id,
            Athlete.deleted_at.is_(None),
            Athlete.status == AthleteStatus.ACTIVE.value,
        )
        .order_by(Athlete.created_at.desc())
        .limit(len(DEMO))
    ).all()
    today = ctx.today()
    for a, (source, status, ago, later, note) in zip(athletes, DEMO, strict=False):
        first = today - timedelta(days=ago)
        db.add(
            Trial(
                club_id=ctx.club_id,
                athlete_id=a.id,
                member_club_id=a.member_club_id,
                source=source.value,
                status=status.value,
                first_contact_on=first,
                trial_date=first + timedelta(days=later),
                trial_time="18:00",
                note=note,
            )
        )
