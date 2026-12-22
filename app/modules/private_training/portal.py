"""The personal cabinet: the athlete's own private trainings. The coach's note, the other
athletes of the training and what it writes off are not shown here (the memberships have
their own card)."""

from __future__ import annotations

from datetime import date
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.models import User
from app.modules.athletes.extensions import PortalCard
from app.modules.athletes.models import Athlete, Discipline
from app.modules.private_training.models import (
    PrivateTraining,
    PrivateTrainingAthlete,
    TrainingStatus,
)
from app.modules.private_training.service import STATUS_TONE

AHEAD, PAST = 10, 5


def card(session: Session, club_id: str, athlete: Athlete, today: date) -> dict[str, Any] | None:
    """What is ahead from today on (a cancelled training too: people must see that it is
    off) and the last held ones."""
    base = (
        select(PrivateTraining, User.display_name, Discipline.name)
        .join(PrivateTrainingAthlete, PrivateTrainingAthlete.training_id == PrivateTraining.id)
        .outerjoin(User, (User.id == PrivateTraining.coach_user_id) & User.deleted_at.is_(None))
        .outerjoin(Discipline, Discipline.id == PrivateTraining.discipline_id)
        .where(
            PrivateTraining.club_id == club_id,
            PrivateTraining.deleted_at.is_(None),
            PrivateTrainingAthlete.athlete_id == athlete.id,
            PrivateTrainingAthlete.deleted_at.is_(None),
            PrivateTrainingAthlete.takes_part.is_(True),
        )
    )
    day, hour = PrivateTraining.held_on, PrivateTraining.starts_at
    held = PrivateTraining.status == TrainingStatus.HELD.value
    ahead = session.execute(
        base.where(day >= today, ~held).order_by(day, hour, PrivateTraining.id).limit(AHEAD)
    ).all()
    past = session.execute(
        base.where(held).order_by(day.desc(), hour.desc(), PrivateTraining.id).limit(PAST)
    ).all()
    if not ahead and not past:
        return None
    return {
        "blocks": [
            (
                key,
                [
                    {"t": t, "coach": coach, "discipline": discipline}
                    for t, coach, discipline in rows
                ],
            )
            for key, rows in (("ahead", ahead), ("past", past))
            if rows
        ],
        "tones": STATUS_TONE,
        "today": today,
    }


CARD = PortalCard(
    key="private_training",
    label_key="module.private_training",
    template="private_training/_portal.html",
    context=card,
    icon="user",
    order=12,
)
