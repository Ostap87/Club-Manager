"""Memberships and payments outlive the card's period (``app.core.retention``)."""

from __future__ import annotations

from collections.abc import Sequence

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.retention import RetentionKeep
from app.modules.membership.models import Membership, Payment


def with_memberships(session: Session, club_id: str, ids: Sequence[str]) -> Sequence[str]:
    """Deleted memberships too: while they are in the trash they can come back, and the
    athlete removed for good would take them and their payments along."""
    found: set[str] = set()
    for model in (Membership, Payment):
        found.update(
            session.scalars(
                select(model.athlete_id).where(model.club_id == club_id, model.athlete_id.in_(ids))
            )
        )
    return sorted(found)


KEEP = [RetentionKeep("membership.retention.keep", with_memberships)]
