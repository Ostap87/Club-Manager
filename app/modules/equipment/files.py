"""What the club still has out with an athlete, for the warning of a deletion for good
(``athlete.files``): the issues go with the athlete, so nobody is deleted for good while a
thing of the club is with them."""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import replace

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.modules.registry import ModuleAccess
from app.modules.athletes.extensions import AthleteDocuments, AthleteFiles
from app.modules.equipment.models import EquipmentIssue, EquipmentItem


def documents(
    session: Session, club_id: str, athlete_ids: Sequence[str]
) -> dict[str, AthleteDocuments]:
    issues: dict[str, list[EquipmentIssue]] = {}
    for issue in session.scalars(
        select(EquipmentIssue).where(
            EquipmentIssue.club_id == club_id, EquipmentIssue.athlete_id.in_(athlete_ids)
        )
    ):
        issues.setdefault(issue.athlete_id, []).append(issue)
    held = {
        i: {issue.item_id for issue in own if issue.is_open and issue.deleted_at is None}
        for i, own in issues.items()
    }
    out = {i: AthleteDocuments("equipment.files.issues", len(own)) for i, own in issues.items()}
    if not any(held.values()):
        return out
    things = session.scalars(
        select(EquipmentItem)
        .where(EquipmentItem.club_id == club_id, EquipmentItem.id.in_(set().union(*held.values())))
        .order_by(EquipmentItem.name, EquipmentItem.id)
    ).all()
    on = ModuleAccess(session, club_id).is_enabled("equipment")
    reason = "equipment.error.held" if on else "equipment.error.held_off"
    for athlete_id, ids in held.items():
        if ids:
            names = tuple(
                f"{i.name} ({i.inventory_number})" if i.inventory_number else i.name
                for i in things
                if i.id in ids
            )
            out[athlete_id] = replace(out[athlete_id], refusal_key=reason, names=names)
    return out


FILES = AthleteFiles("equipment", documents, order=60)
