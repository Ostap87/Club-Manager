"""What the module puts into the administrator's list of deleted records. A deleted
training writes nothing off; restored, it counts again by its status."""

from __future__ import annotations

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.context import ClubContext
from app.core.purge import purge_kind
from app.core.trash import TrashKind, day, join
from app.modules.athletes.trash import athlete_name
from app.modules.private_training.models import PrivateTraining, PrivateTrainingAthlete
from app.modules.private_training.service import PrivateTrainingService


def _title(session: Session, t: PrivateTraining) -> str:
    ids = session.scalars(
        select(PrivateTrainingAthlete.athlete_id)
        .where(
            PrivateTrainingAthlete.training_id == t.id,
            PrivateTrainingAthlete.takes_part.is_(True),
        )
        .order_by(PrivateTrainingAthlete.created_at, PrivateTrainingAthlete.id)
        .limit(3)
    ).all()
    return join(", ".join(athlete_name(session, a) for a in ids), day(t.held_on), t.starts_at)


def _restore(session: Session, ctx: ClubContext, t: PrivateTraining) -> None:
    PrivateTrainingService(session, ctx).restore(t)


KINDS = [
    TrashKind(
        "private_training",
        PrivateTraining,
        "private_training.trash",
        _title,
        restore=_restore,
        purge=purge_kind("private_training_athlete", children=lambda _s, t: list(t.participants)),
        order=63,
    ),
]
