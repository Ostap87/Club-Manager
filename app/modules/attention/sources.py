"""The core's own sources: backups, and accounts that opened or took out unusually many
personal cards. They belong to no module, so the page brings them itself; only the
super-administrator sees them."""

from __future__ import annotations

from collections.abc import Iterator

from app.core.attention import (
    DANGER,
    WARNING,
    AttentionItem,
    AttentionQuery,
    AttentionSource,
)
from app.core.backup import current_health, current_success, encryption_state, mirror
from app.core.backup.keys import MISSING
from app.core.watch import PAGE as PERSONAL_PAGE
from app.core.watch import alerts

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
    first = mirror.primary_club(q.session)
    if mirror.choice(first).last_error:
        yield AttentionItem(
            key="mirror",
            occurrence="error",
            title=q.t.gettext("attention.backup.mirror"),
            subject=subject,
            tone=DANGER,
            href=PAGE,
        )
    if encryption_state(first) == MISSING:  # it was on: the new backups are plain
        yield AttentionItem(
            key="encryption",
            occurrence="missing",
            title=q.t.gettext("attention.backup.encryption"),
            subject=subject,
            tone=DANGER,
            href=f"{PAGE}/encryption",
        )


def many_cards(q: AttentionQuery) -> Iterator[AttentionItem]:
    """An account opened or took out unusually many cards: who and how many, never whose."""
    for a in alerts(q.session, q.ctx.club_id):
        yield AttentionItem(
            key=f"{a.kind}:{a.user_id}:{a.at:%Y%m%d}",
            occurrence="over",
            title=q.t.gettext(f"attention.watch.{a.kind}"),
            subject=a.name,
            detail=q.t.ngettext(f"watch.detail.{a.kind}", a.count),
            since=q.day(a.at),
            tone=WARNING,
            href=PERSONAL_PAGE,
        )


SOURCES = [
    AttentionSource(
        "attention.watch",
        "attention.watch.title",
        many_cards,
        icon="shield",
        order=88,
        superadmin_only=True,
    ),
    AttentionSource(
        "attention.backup",
        "attention.backup.title",
        backups,
        icon="save",
        order=90,
        superadmin_only=True,
    ),
]
