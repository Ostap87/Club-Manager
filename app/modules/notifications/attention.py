"""The club's own notices on «Потребує уваги» (``app/core/attention.py``): what Telegram or
the club's mail did not deliver, one item per channel and not per letter. For whoever may
open the delivery log; what the server answered stays there."""

from __future__ import annotations

from collections.abc import Iterator
from datetime import timedelta

from sqlalchemy import ColumnElement, and_, func, or_, select

from app.core.attention import (
    DANGER,
    FAILURES_SHOWN,
    WARNING,
    AttentionItem,
    AttentionQuery,
    AttentionSource,
)
from app.core.db import utcnow
from app.modules.notifications.models import Channel, Delivery, DeliveryStatus

DELAYED_AFTER = timedelta(hours=1)
CHANNELS = (Channel.EMAIL.value, Channel.TELEGRAM.value)


def deliveries(q: AttentionQuery) -> Iterator[AttentionItem]:
    now = utcnow()
    late = now - DELAYED_AFTER
    # Given up: no next attempt is planned.
    failed = and_(
        Delivery.status == DeliveryStatus.FAILED.value, Delivery.next_attempt_at.is_(None)
    )
    # Waiting although its time has come (the quiet hours of a cabinet move that time).
    waiting = and_(
        Delivery.status.in_((DeliveryStatus.QUEUED.value, DeliveryStatus.FAILED.value)),
        or_(
            Delivery.next_attempt_at < late,
            and_(
                Delivery.status == DeliveryStatus.QUEUED.value,
                Delivery.next_attempt_at.is_(None),
                Delivery.created_at < late,
            ),
        ),
    )
    yield from _items(q, "failed", failed, DeliveryStatus.FAILED.value)
    yield from _items(q, "delayed", waiting, "")


def _items(
    q: AttentionQuery, what: str, cond: ColumnElement[bool], status: str
) -> Iterator[AttentionItem]:
    rows = q.session.execute(
        select(
            Delivery.channel,
            func.count(),
            func.min(Delivery.created_at),
            func.max(Delivery.updated_at),
        )
        .where(
            Delivery.club_id == q.ctx.club_id,
            Delivery.channel.in_(CHANNELS),
            Delivery.created_at >= utcnow() - FAILURES_SHOWN,
            cond,
        )
        .group_by(Delivery.channel)
        .order_by(Delivery.channel)
    )
    for channel, count, first, last in rows:
        yield AttentionItem(
            key=f"{what}:{channel}",
            occurrence=what,
            # One more failure is news; one more letter in a stuck queue is not.
            moment=last if what == "failed" else None,
            title=q.t.gettext(f"notifications.attention.{what}"),
            subject=q.t.gettext(f"notifications.channel.{channel}"),
            detail=q.t.ngettext("notifications.attention.count", int(count)),
            since=q.day(first),
            tone=DANGER if what == "failed" else WARNING,
            href="/admin/notifications" + (f"?status={status}" if status else ""),
            action_key="notifications.attention.open",
        )


SOURCES = [
    AttentionSource(
        "notifications.delivery",
        "notifications.attention.title",
        deliveries,
        icon="bell",
        order=70,
        admin_right="admin.options",
    )
]
