"""What the club still has out with an athlete, for the warning of a deletion for good
(``athlete.files``): the issues go with the athlete."""

from __future__ import annotations

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.modules.athletes.extensions import AthleteDocuments, AthleteFiles
from app.modules.equipment.models import EquipmentIssue


def documents(session: Session, club_id: str, athlete_id: str) -> AthleteDocuments | None:
    rows = session.scalars(
        select(EquipmentIssue).where(
            EquipmentIssue.club_id == club_id, EquipmentIssue.athlete_id == athlete_id
        )
    ).all()
    out = sum(1 for i in rows if i.is_open and i.deleted_at is None)
    if out:
        return AthleteDocuments("equipment.files.not_returned", out)
    return AthleteDocuments("equipment.files.issues", len(rows)) if rows else None


FILES = AthleteFiles("equipment", documents, order=60)
