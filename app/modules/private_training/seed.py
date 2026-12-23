"""Demo private trainings: two of today, one ahead, held ones and a cancelled one."""

from __future__ import annotations

from datetime import timedelta

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.context import ClubContext
from app.core.models import User, UserClub
from app.core.rbac.permissions import Role
from app.modules.athletes.models import Athlete, AthleteStatus
from app.modules.private_training.models import (
    PrivateTraining,
    PrivateTrainingAthlete,
    TrainingStatus,
)

# (days from today, start, minutes, how many athletes, status, note)
DEMO = (
    (0, "12:00", 60, 1, TrainingStatus.PLANNED, "Підготовка до турніру: стійка."),
    (0, "16:30", 90, 2, TrainingStatus.PLANNED, None),
    (2, "10:00", 60, 1, TrainingStatus.PLANNED, None),
    (-3, "12:00", 60, 1, TrainingStatus.HELD, "Відпрацювали проходи в ноги."),
    (-7, "17:00", 60, 2, TrainingStatus.HELD, None),
    (-5, "12:00", 60, 1, TrainingStatus.CANCELLED, "Спортсмен захворів."),
)


def seed(db: Session, ctx: ClubContext, count: int) -> None:
    found = select(PrivateTraining.id).where(PrivateTraining.club_id == ctx.club_id)
    if db.scalar(found.limit(1)):
        return
    athletes = db.scalars(
        select(Athlete)
        .where(
            Athlete.club_id == ctx.club_id,
            Athlete.deleted_at.is_(None),
            Athlete.status == AthleteStatus.ACTIVE.value,
        )
        .order_by(Athlete.sort_name)
        .limit(sum(row[3] for row in DEMO))
    ).all()
    coach = db.scalar(
        select(User.id)
        .join(UserClub, UserClub.user_id == User.id)
        .where(
            UserClub.club_id == ctx.club_id,
            UserClub.role == Role.COACH.value,
            User.deleted_at.is_(None),
        )
        .order_by(User.created_at)
        .limit(1)
    )
    today, queue = ctx.today(), list(athletes)
    for shift, starts_at, minutes, size, status, note in DEMO:
        chosen, queue = queue[:size], queue[size:]
        if not chosen:
            return
        db.add(
            PrivateTraining(
                club_id=ctx.club_id,
                coach_user_id=coach,
                held_on=today + timedelta(days=shift),
                starts_at=starts_at,
                duration_min=minutes,
                place="Зал 2",
                note=note,
                status=status.value,
                participants=[
                    PrivateTrainingAthlete(club_id=ctx.club_id, athlete_id=a.id) for a in chosen
                ],
            )
        )
    db.flush()
