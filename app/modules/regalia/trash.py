"""What the regalia module puts into the administrator's trash (``app/core/trash.py``)."""

from __future__ import annotations

from sqlalchemy.orm import Session

from app.core.purge import purge_kind
from app.core.trash import TrashKind, day, join
from app.modules.athletes.models import Athlete
from app.modules.athletes.trash import athlete_name
from app.modules.regalia.models import RankAward, Title
from app.modules.sport.models import Rank


def _award(session: Session, a: RankAward) -> str:
    rank = session.get(Rank, a.rank_id)
    return join(
        athlete_name(session, a.athlete_id),
        rank.name if rank is not None else "",
        day(a.awarded_on),
    )


def _title(session: Session, t: Title) -> str:
    return join(athlete_name(session, t.athlete_id), t.name, day(t.awarded_on))


KINDS = [
    TrashKind(
        "rank_award",
        RankAward,
        "regalia.trash.rank_award",
        _award,
        parents=(("athlete_id", Athlete),),
        purge=purge_kind(),
        order=50,
    ),
    TrashKind(
        "athlete_title",
        Title,
        "regalia.trash.title",
        _title,
        parents=(("athlete_id", Athlete),),
        purge=purge_kind(),
        order=52,
    ),
]
