"""Who has a thing of the club, or whose deposit is on record, stays past the card's
period (``app.core.retention``)."""

from __future__ import annotations

from collections.abc import Sequence

from sqlalchemy import or_, select
from sqlalchemy.orm import Session

from app.core.retention import RetentionKeep
from app.modules.equipment.models import EquipmentIssue


def with_things(session: Session, club_id: str, ids: Sequence[str]) -> Sequence[str]:
    return session.scalars(
        select(EquipmentIssue.athlete_id)
        .where(
            EquipmentIssue.club_id == club_id,
            EquipmentIssue.athlete_id.in_(ids),
            or_(EquipmentIssue.returned_on.is_(None), EquipmentIssue.deposit.is_not(None)),
        )
        .distinct()
    ).all()


KEEP = [RetentionKeep("equipment.retention.keep", with_things)]
