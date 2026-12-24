"""Confirmed relatives are one family (``athlete.family_links``), as for the discounts."""

from __future__ import annotations

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.modules.family.models import CONFIRMED, FamilyRelation


def links(session: Session, club_id: str) -> list[tuple[str, str]]:
    """``(athlete id, relation id)``: both people of every relation the club confirmed."""
    rows = session.execute(
        select(FamilyRelation.id, FamilyRelation.athlete_id, FamilyRelation.other_id).where(
            FamilyRelation.club_id == club_id,
            FamilyRelation.status == CONFIRMED,
            FamilyRelation.deleted_at.is_(None),
        )
    )
    return [(who, relation_id) for relation_id, one, two in rows for who in (one, two)]
