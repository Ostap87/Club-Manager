"""What the equipment module puts into the administrator's trash (``app/core/trash.py``)."""

from __future__ import annotations

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.context import ClubContext
from app.core.purge import purge_kind
from app.core.trash import TrashError, TrashKind, day, join, restore_row
from app.modules.athletes.models import Athlete
from app.modules.athletes.trash import athlete_name
from app.modules.equipment.models import EquipmentIssue, EquipmentItem
from app.modules.equipment.service import LOST, TAKEN, conflict


def _item(_session: Session, i: EquipmentItem) -> str:
    return join(i.name, i.size, i.inventory_number)


def _issue(session: Session, i: EquipmentIssue) -> str:
    item = session.get(EquipmentItem, i.item_id)
    name = item.name if item is not None else ""
    return join(name, athlete_name(session, i.athlete_id), day(i.issued_on))


def _restore_issue(session: Session, ctx: ClubContext, i: EquipmentIssue) -> None:
    """Refused when the thing was given to somebody else for those days meanwhile. The thing
    is held as in the service: nobody deletes it or gives it out in between."""
    item = session.scalar(
        select(EquipmentItem)
        .where(EquipmentItem.id == i.item_id, EquipmentItem.deleted_at.is_(None))
        .with_for_update()
        .execution_options(populate_existing=True)
    )
    if item is None:
        raise TrashError("trash.error.parent")
    if i.is_open and item.condition == LOST:
        raise TrashError("equipment.error.lost")
    reason = conflict(session, i.item_id, i.issued_on, i.returned_on, skip=i.id)
    if reason is not None:
        raise TrashError(TAKEN if reason == TAKEN else "equipment.error.restore_overlap")
    restore_row(session, ctx, i)


KINDS = [
    TrashKind(
        "equipment_item",
        EquipmentItem,
        "equipment.trash.item",
        _item,
        # Its history of issues goes with it (a thing that is issued cannot be deleted).
        purge=purge_kind("equipment_issue"),
        purge_note=lambda _s, _ctx, _row, t: str(t.gettext("equipment.trash.item_note")),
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
