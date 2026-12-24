"""Paid federation fees outlive the card's period (``app.core.retention``)."""

from __future__ import annotations

from collections.abc import Sequence

from sqlalchemy import or_, select
from sqlalchemy.orm import Session

from app.core.retention import RetentionKeep
from app.modules.sport.models import FederationMembership


def with_fees(session: Session, club_id: str, ids: Sequence[str]) -> Sequence[str]:
    return session.scalars(
        select(FederationMembership.athlete_id)
        .where(
            FederationMembership.club_id == club_id,
            FederationMembership.athlete_id.in_(ids),
            or_(
                FederationMembership.fee_paid.is_(True),
                FederationMembership.fee_amount.is_not(None),
            ),
        )
        .distinct()
    ).all()


KEEP = [RetentionKeep("sport.retention.keep", with_fees)]
