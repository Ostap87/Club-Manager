"""What the club still has out with an athlete, for the warning of a deletion for good
(``athlete.files``): the issues go with the athlete, so nobody is deleted for good while a
thing of the club is with them."""

from __future__ import annotations

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.modules.registry import ModuleAccess
from app.modules.athletes.extensions import AthleteDocuments, AthleteFiles
from app.modules.equipment.models import EquipmentIssue, EquipmentItem


def documents(session: Session, club_id: str, athlete_id: str) -> AthleteDocuments | None:
    rows = session.scalars(
        select(EquipmentIssue).where(
            EquipmentIssue.club_id == club_id, EquipmentIssue.athlete_id == athlete_id
        )
    ).all()
    held = [i.item_id for i in rows if i.is_open and i.deleted_at is None]
    if held:
        things = session.scalars(
            select(EquipmentItem)
            .where(EquipmentItem.club_id == club_id, EquipmentItem.id.in_(held))
            .order_by(EquipmentItem.name, EquipmentItem.id)
        )
        names = tuple(
            f"{i.name} ({i.inventory_number})" if i.inventory_number else i.name for i in things
        )
        on = ModuleAccess(session, club_id).is_enabled("equipment")
        reason = "equipment.error.held" if on else "equipment.error.held_off"
        return AthleteDocuments(
            "equipment.files.issues", len(rows), refusal_key=reason, names=names
        )
    return AthleteDocuments("equipment.files.issues", len(rows)) if rows else None


FILES = AthleteFiles("equipment", documents, order=60)
