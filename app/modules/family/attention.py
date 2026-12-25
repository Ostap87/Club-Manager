"""Relations that wait for the staff on «Потребує уваги» (``app/core/attention.py``)."""

from __future__ import annotations

from collections.abc import Iterable, Iterator

from app.core.attention import WARNING, AttentionItem, AttentionQuery, AttentionSource
from app.core.ui import blocked_path
from app.modules.athletes.service import CORE
from app.modules.family.models import WAITING
from app.modules.family.service import EDIT, Relative, StaffFamily


def _items(
    q: AttentionQuery, found: Iterable[Relative], occurrence: str
) -> Iterator[AttentionItem]:
    for r in found:
        yield AttentionItem(
            key=r.relation.id,
            occurrence=occurrence,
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


def waiting(q: AttentionQuery) -> Iterator[AttentionItem]:
    if not blocked_path(q.session, q.ctx.actor, "/athletes"):
        yield from _items(q, StaffFamily(q.session, q.ctx, q.perms).waiting(), WAITING)


def doubtful(q: AttentionQuery) -> Iterator[AttentionItem]:
    """Confirmed parents whom a corrected card no longer allows."""
    if not blocked_path(q.session, q.ctx.actor, "/athletes"):
        yield from _items(q, StaffFamily(q.session, q.ctx, q.perms).doubtful(), "doubt")


SOURCES = [
    AttentionSource(
        "family.waiting",
        "family.attention.title",
        waiting,
        icon="users",
        order=46,
        # Who may answer depends on the relation: ``StaffFamily.waiting`` asks for each.
        permissions=(CORE,),
        or_proposals=(EDIT,),
    ),
    AttentionSource(
        "family.doubt",
        "family.doubt.title",
        doubtful,
        icon="users",
        order=47,
        permissions=(CORE,),
        actions=(EDIT,),
    ),
]
