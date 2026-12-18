"""What the sport module puts into the administrator's trash (``app/core/trash.py``)."""

from __future__ import annotations

from sqlalchemy.orm import Session

from app.core.purge import purge_kind
from app.core.trash import TrashKind, join
from app.modules.athletes.models import Athlete, Discipline
from app.modules.athletes.trash import athlete_name
from app.modules.sport.models import Federation, FederationMembership, WeightCategory


def _membership(session: Session, m: FederationMembership) -> str:
    federation = session.get(Federation, m.federation_id)
    return join(
        athlete_name(session, m.athlete_id),
        federation.short_name if federation is not None else "",
        m.season,
    )


def _category(session: Session, c: WeightCategory) -> str:
    discipline = session.get(Discipline, c.discipline_id) if c.discipline_id else None
    return join(c.name, discipline.name if discipline is not None else "", c.age_group)


KINDS = [
    TrashKind(
        "federation_membership",
        FederationMembership,
        "sport.trash.membership",
        _membership,
        parents=(("athlete_id", Athlete),),
        purge=purge_kind(),
        order=80,
    ),
    TrashKind(
        "weight_category",
        WeightCategory,
        "sport.trash.weight_category",
        _category,
        purge=purge_kind(),
        order=82,
    ),
]
