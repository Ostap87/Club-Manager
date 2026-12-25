"""Things not returned in time on «Потребує уваги» (``app/core/attention.py``)."""

from __future__ import annotations

from collections.abc import Iterator

from app.core.attention import DANGER, AttentionItem, AttentionQuery, AttentionSource
from app.modules.equipment.service import ISSUE, ITEM, OVERDUE, EquipmentService

ALL = 10_000  # the page counts and splits the items itself


def overdue(q: AttentionQuery) -> Iterator[AttentionItem]:
    svc = EquipmentService(q.session, q.ctx)
    can_return = svc.can_update_issues()
    for r in svc.issues(status=OVERDUE, limit=ALL, names_only=True):
        name = f"{r.athlete.last_name} {r.athlete.first_name}"
        if r.athlete.deleted_at is not None:  # an administrator still has to get the thing back
            name = f"{name} {q.t.gettext('equipment.athlete_deleted')}"
        item = f"/equipment/items/{r.item.id}"
        yield AttentionItem(
            key=r.issue.id,
            occurrence=f"overdue:{r.issue.due_on.isoformat()}",
            title=q.t.gettext("equipment.attention.overdue"),
            subject=name,
            athlete_id=r.athlete.id,
            detail=" · ".join(p for p in (r.item.name, r.item.size, r.item.inventory_number) if p),
            due=r.issue.due_on,
            tone=DANGER,
            href=f"/equipment/issues/{r.issue.id}/return" if can_return else item,
            action_key="equipment.attention.return" if can_return else "attention.action.open",
        )


SOURCES = [
    AttentionSource(
        "equipment.return",
        "equipment.attention.title",
        overdue,
        icon="archive",
        order=45,
        permissions=(ITEM, ISSUE),
    )
]
