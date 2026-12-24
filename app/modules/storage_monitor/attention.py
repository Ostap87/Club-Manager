"""Little free space on «Потребує уваги» (``app/core/attention.py``), on the disk of the
installation or in the club's cloud: the super-administrator's matter, like the page."""

from __future__ import annotations

from collections.abc import Iterator

from app.core.attention import (
    DANGER,
    WARNING,
    AttentionItem,
    AttentionQuery,
    AttentionSource,
    AttentionUnknown,
)
from app.core.storage import storage_settings
from app.core.storage.space import format_size, space_status
from app.modules.storage_monitor.service import MODULE, quotas

PAGE = "/admin/storage"


def space(q: AttentionQuery) -> Iterator[AttentionItem]:
    status = space_status(storage_settings())
    if status.low:
        yield AttentionItem(
            key="disk",
            occurrence=status.level,
            title=q.t.gettext(f"storage_monitor.level.{status.level}"),
            subject=q.t.gettext("storage_monitor.disk.title"),
            detail=q.t.gettext(
                "storage_monitor.attention.free",
                free=format_size(status.free, q.t.gettext),
                percent=status.free_percent,
            ),
            tone=DANGER if status.level == "critical" else WARNING,
            href=PAGE,
            installation=True,
        )
    for quota in quotas(q.session, q.ctx.club_id):
        if quota.low:
            yield AttentionItem(
                key=f"cloud:{quota.provider_label_key}",
                occurrence="low",
                title=q.t.gettext("storage_monitor.level.warn"),
                subject=q.t.gettext(quota.provider_label_key),
                detail=q.t.gettext("storage_monitor.cloud.low"),
                href=PAGE,
            )


def space_troubles(q: AttentionQuery) -> Iterator[AttentionItem]:
    if space_status(storage_settings()).level == "unknown":
        raise AttentionUnknown
    yield from space(q)


SOURCES = [
    AttentionSource(
        f"{MODULE}.space",
        "storage_monitor.attention.title",
        space,
        icon="server",
        order=91,
        superadmin_only=True,
        troubles=space_troubles,
    )
]
