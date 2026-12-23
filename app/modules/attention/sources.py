"""The one source of the core's own: backups. They belong to no module, so the page brings
them itself; they cover every club, so only the super-administrator sees them."""

from __future__ import annotations

from collections.abc import Iterator

from app.core.attention import (
    DANGER,
    WARNING,
    AttentionItem,
    AttentionQuery,
    AttentionSource,
)
from app.core.backup import current_health, current_success, mirror

PAGE = "/admin/backups"


def backups(q: AttentionQuery) -> Iterator[AttentionItem]:
    health = current_health()
    if health is None:  # backups are not set up in this process
        return
    level = health.level
    if level == "ok" and current_success(health) is None:
        level = "missing"  # the last archive is not where it was written
    since = q.day(health.last_success_at) if health.last_success_at else None
    subject = q.t.gettext("attention.backup.subject")
    if level != "ok":
        yield AttentionItem(
            key="backup",
            occurrence=level,
            title=q.t.gettext(f"attention.backup.{level}"),
            subject=subject,
            since=since,
            tone=WARNING if level == "warn" else DANGER,
            href=PAGE,
        )
    if mirror.choice(mirror.primary_club(q.session)).last_error:
        yield AttentionItem(
            key="mirror",
            occurrence="error",
            title=q.t.gettext("attention.backup.mirror"),
            subject=subject,
            tone=DANGER,
            href=PAGE,
        )


SOURCES = [
    AttentionSource(
        "attention.backup",
        "attention.backup.title",
        backups,
        icon="save",
        order=90,
        superadmin_only=True,
    )
]
