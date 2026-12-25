"""The personal cabinet: the club's things the athlete has now. The staff's note
stays with the staff; what was returned is told in the history (``equipment/history.py``)."""

from __future__ import annotations

from datetime import date, timedelta
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.context import ClubContext
from app.core.i18n import Translator
from app.core.money import fmt_money
from app.modules.athletes.extensions import PORTAL_TRAINING, PortalBrief, PortalCard
from app.modules.athletes.models import Athlete
from app.modules.equipment.models import EquipmentIssue, EquipmentItem

SOON = timedelta(days=3)  # a thing to return this soon is on the first page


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


def brief(
    session: Session, ctx: ClubContext, athlete: Athlete, card: dict[str, Any], t: Translator
) -> list[PortalBrief]:
    last = ctx.today() + SOON
    return [
        PortalBrief(
            t.gettext(
                "equipment.portal.brief", name=thing["name"], date=f"{thing['due_on']:%d.%m.%Y}"
            ),
            "danger" if thing["overdue"] else "warning",
        )
        for thing in card["things"]
        if thing["due_on"] <= last
    ]


def out(card: dict[str, Any]) -> dict[str, Any]:
    return {
        "things": [{**thing, "due_on": thing["due_on"].isoformat()} for thing in card["things"]]
    }


CARD = PortalCard(
    key="equipment",
    label_key="equipment.portal.title",
    template="equipment/_portal.html",
    context=card,
    icon="archive",
    order=75,
    section=PORTAL_TRAINING,
    brief=brief,
    out=out,
)
