"""The personal cabinet: the club's things the athlete has now. The staff's note and the
history stay with the staff."""

from __future__ import annotations

from datetime import date
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.money import fmt_money
from app.modules.athletes.extensions import PortalCard
from app.modules.athletes.models import Athlete
from app.modules.equipment.models import EquipmentIssue, EquipmentItem


def card(session: Session, club_id: str, athlete: Athlete, today: date) -> dict[str, Any] | None:
    rows = session.execute(
        select(EquipmentIssue, EquipmentItem)
        .join(EquipmentItem, EquipmentItem.id == EquipmentIssue.item_id)
        .where(
            EquipmentIssue.club_id == club_id,
            EquipmentIssue.athlete_id == athlete.id,
            EquipmentIssue.deleted_at.is_(None),
            EquipmentIssue.returned_on.is_(None),
        )
        .order_by(EquipmentIssue.due_on, EquipmentIssue.id)
    ).all()
    if not rows:
        return None
    return {
        "things": [
            {
                "name": item.name,
                "size": item.size,
                "due_on": issue.due_on,
                "overdue": issue.overdue_on(today),
                "deposit": fmt_money(issue.deposit, issue.currency),
            }
            for issue, item in rows
        ]
    }


CARD = PortalCard(
    key="equipment",
    label_key="equipment.portal.title",
    template="equipment/_portal.html",
    context=card,
    icon="archive",
    order=75,
)
