"""Relations that wait for the staff on «Потребує уваги» (``app/core/attention.py``)."""

from __future__ import annotations

from collections.abc import Iterator

from app.core.attention import WARNING, AttentionItem, AttentionQuery, AttentionSource
from app.core.ui import blocked_path
from app.modules.athletes.service import CORE
from app.modules.family.models import WAITING
from app.modules.family.service import EDIT, StaffFamily


def waiting(q: AttentionQuery) -> Iterator[AttentionItem]:
    if blocked_path(q.session, q.ctx.actor, "/athletes"):
        return
    for r in StaffFamily(q.session, q.ctx, q.perms).waiting():
        yield AttentionItem(
            key=r.relation.id,
            occurrence=WAITING,
            title=q.t.gettext(
                "family.attention.item", word=q.t.gettext(r.word), name=r.other.short_name
            ),
            subject=r.athlete.short_name,
            athlete_id=r.athlete.id,
            since=q.day(r.relation.created_at),
            tone=WARNING,
            href=f"/athletes/{r.athlete.id}/family#relation-{r.relation.id}",
            action_key="family.attention.action",
        )


SOURCES = [
    AttentionSource(
        "family.waiting",
        "family.attention.title",
        waiting,
        icon="users",
        order=46,
        permissions=(CORE,),
        actions=(EDIT,),
    )
]
