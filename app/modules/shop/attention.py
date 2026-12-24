"""Goods that should have arrived already on «Потребує уваги» (``app/core/attention.py``).
Families are not shown a day that is over; the staff is asked to name a new one."""

from __future__ import annotations

from collections.abc import Iterator

from app.core.attention import AttentionItem, AttentionQuery, AttentionSource
from app.modules.shop.service import ITEM, ShopService


def late(q: AttentionQuery) -> Iterator[AttentionItem]:
    for item in ShopService(q.session, q.ctx, q.perms).items():
        sizes = item.late(q.today)
        if not sizes:
            continue
        day = min(d for s in sizes if (d := s.expected(item)) is not None)
        yield AttentionItem(
            key=item.id,
            occurrence=f"late:{day.isoformat()}",
            title=q.t.gettext("shop.attention.late"),
            subject=item.name,
            detail=", ".join(s.name for s in sizes if s.name),
            due=day,
            href=f"/shop/items/{item.id}/stock",
            action_key="shop.attention.action",
        )


SOURCES = [
    AttentionSource(
        "shop.expected",
        "shop.attention.title",
        late,
        icon="package",
        order=60,
        permissions=(ITEM,),
        actions=(f"{ITEM}.update",),
    )
]
