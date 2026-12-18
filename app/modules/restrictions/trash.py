"""What the restrictions module puts into the administrator's trash (``app/core/trash.py``)."""

from __future__ import annotations

from sqlalchemy.orm import Session

from app.core.purge import purge_kind
from app.core.trash import TrashKind, day, join
from app.modules.athletes.models import Athlete
from app.modules.athletes.trash import athlete_name
from app.modules.restrictions.models import Restriction


def _restriction(session: Session, r: Restriction) -> str:
    return join(athlete_name(session, r.athlete_id), r.title, day(r.since))


KINDS = [
    TrashKind(
        "restriction",
        Restriction,
        "restrictions.trash.restriction",
        _restriction,
        parents=(("athlete_id", Athlete),),
        purge=purge_kind(),
        order=58,
    ),
]
