"""What the equipment module puts into the administrator's trash (``app/core/trash.py``)."""

from __future__ import annotations

from sqlalchemy.orm import Session

from app.core.context import ClubContext
from app.core.purge import purge_kind
from app.core.trash import TrashError, TrashKind, day, join, restore_row
from app.modules.athletes.models import Athlete
from app.modules.athletes.trash import athlete_name
from app.modules.equipment.models import EquipmentIssue, EquipmentItem
from app.modules.equipment.service import conflict


def _item(_session: Session, i: EquipmentItem) -> str:
    return join(i.name, i.size, i.inventory_number)


def _issue(session: Session, i: EquipmentIssue) -> str:
    item = session.get(EquipmentItem, i.item_id)
    name = item.name if item is not None else ""
    return join(name, athlete_name(session, i.athlete_id), day(i.issued_on))


def _restore_issue(session: Session, ctx: ClubContext, i: EquipmentIssue) -> None:
    """Refused when the thing was given to somebody else for those days meanwhile."""
    reason = conflict(session, i.item_id, i.issued_on, i.returned_on, skip=i.id)
    if reason is not None:
        raise TrashError(reason)
    restore_row(session, ctx, i)


KINDS = [
    TrashKind(
        "equipment_item",
        EquipmentItem,
        "equipment.trash.item",
        _item,
        # Its history of issues goes with it (a thing that is issued cannot be deleted).
        purge=purge_kind("equipment_issue"),
        order=70,
    ),
    TrashKind(
        "equipment_issue",
        EquipmentIssue,
        "equipment.trash.issue",
        _issue,
        parents=(("item_id", EquipmentItem), ("athlete_id", Athlete)),
        restore=_restore_issue,
        purge=purge_kind(),
        order=71,
    ),
]
