"""What the club's equipment tells in the athlete's history (``athlete.timeline``): a thing
handed out and a thing returned. Neither the deposit nor the staff's note."""

from __future__ import annotations

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.context import ClubContext
from app.core.i18n import Translator
from app.modules.athletes.extensions import TimelineEntry, in_cabinet
from app.modules.athletes.models import Athlete
from app.modules.equipment.models import EquipmentIssue, EquipmentItem
from app.modules.equipment.service import EquipmentService


def entries(
    session: Session, ctx: ClubContext, athlete: Athlete, t: Translator
) -> list[TimelineEntry]:
    # The staff reads who has a thing with both rights, as on the pages of the equipment.
    if not in_cabinet(ctx) and not EquipmentService(session, ctx).can_see_issues():
        return []
    rows = session.execute(
        select(EquipmentIssue, EquipmentItem)
        .join(EquipmentItem, EquipmentItem.id == EquipmentIssue.item_id)
        .where(
            EquipmentIssue.club_id == ctx.club_id,
            EquipmentIssue.athlete_id == athlete.id,
            EquipmentIssue.deleted_at.is_(None),
        )
        .order_by(EquipmentIssue.issued_on.desc(), EquipmentIssue.id.desc())
    ).all()
    out = []
    for issue, item in rows:
        opens = not in_cabinet(ctx) and item.deleted_at is None
        href = f"/equipment/items/{item.id}" if opens else None
        name = f"«{item.name}»"
        if item.size:
            name = t.gettext("equipment.history.size", item=name, size=item.size)
        until = ""
        if issue.returned_on is not None:
            text = t.gettext("equipment.history.returned", item=name)
            out.append(TimelineEntry(issue.returned_on, "thing_returned", text, href=href))
        else:
            until = t.gettext("equipment.history.until", date=f"{issue.due_on:%d.%m.%Y}")
        text = t.gettext("equipment.history.given", item=name)
        out.append(TimelineEntry(issue.issued_on, "thing_given", text, until, href=href))
    return out
