"""What the private trainings tell in the athlete's history (``athlete.timeline``): those that
were held. The staff's note, the other athletes and what was written off stay out."""

from __future__ import annotations

from typing import Any

from sqlalchemy.orm import Session

from app.core.context import ClubContext
from app.core.i18n import Translator
from app.modules.athletes.extensions import TimelineEntry, in_cabinet
from app.modules.athletes.models import Athlete
from app.modules.private_training.models import PrivateTraining, TrainingStatus
from app.modules.private_training.portal import own
from app.modules.private_training.service import PATH, PrivateTrainingService


def entries(
    session: Session, ctx: ClubContext, athlete: Athlete, t: Translator
) -> list[TimelineEntry]:
    held = PrivateTraining.status == TrainingStatus.HELD.value
    latest = (PrivateTraining.held_on.desc(), PrivateTraining.starts_at.desc())
    found: list[tuple[Any, str]]
    if in_cabinet(ctx):
        rows = session.execute(own(ctx.club_id, athlete).where(held).order_by(*latest)).all()
        found = [(training, coach or "") for training, coach, _discipline in rows]
    else:
        found = PrivateTrainingService(session, ctx).held_with(athlete)
    return [
        TimelineEntry(
            x.held_on,
            "private_training",
            t.gettext("private_training.history.held"),
            t.gettext("private_training.history.coach", name=coach) if coach else "",
            href=None if in_cabinet(ctx) else f"{PATH}/{x.id}",
        )
        for x, coach in found
    ]
