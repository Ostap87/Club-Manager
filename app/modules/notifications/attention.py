"""The club's own notices on «Потребує уваги» (``app/core/attention.py``): what Telegram or
the club's mail did not deliver, one item per channel and not per letter. For whoever may
open the delivery log; what the server answered stays there."""

from __future__ import annotations

from collections.abc import Iterator
from datetime import UTC, datetime, timedelta

from sqlalchemy import ColumnElement, and_, func, or_, select

from app.core.attention import (
    DANGER,
    FAILURES_SHOWN,
    WARNING,
    AttentionItem,
    AttentionQuery,
    AttentionSource,
)
from app.core.audit.visibility import visible_to
from app.core.db import utcnow
from app.core.models import AuditLog
from app.modules.notifications.guard import INTERRUPTED
from app.modules.notifications.models import Channel, Delivery, DeliveryStatus
from app.modules.notifications.service import not_the_owners

DELAYED_AFTER = timedelta(hours=1)
# How the errors of :mod:`.channels` begin that are the channel's own: one is enough.
OF_THE_CHANNEL = (
    "SMTP authentication failed",
    "SMTP is not configured",
    "SMTP unreachable",
    "SMTP tls",
    "Telegram is unreachable",
    "Telegram bot token is not configured",
    "Telegram 401",
    "Telegram 404",
)
# Those that say nothing about the channel, and one that says nothing at all (the program was
# stopped on the way). Any other (a letter refused for its words) counts when two people
# got nothing.
OF_ONE_ADDRESS = ("SMTP: recipient refused", "Telegram 400", "Telegram 403", INTERRUPTED)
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
            not_the_owners(q.ctx.actor),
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


def _worked(q: AttentionQuery, channel: str, now: datetime) -> datetime | None:
    """The last time a message left by the channel; for mail also a test letter that was
    accepted, which is not in the delivery log (``mail_settings.test``)."""
    moments = [
        q.session.scalar(
            select(func.max(Delivery.sent_at)).where(
                Delivery.club_id == q.ctx.club_id,
                Delivery.channel == channel,
                Delivery.sent_at <= now,
            )
        )
    ]
    if channel == Channel.EMAIL.value:
        tests = q.session.scalars(
            select(AuditLog)
            .where(
                AuditLog.club_id == q.ctx.club_id,
                AuditLog.entity_type == "club_mail",
                AuditLog.action == "mail_club_test",
                AuditLog.created_at <= now,
                visible_to(q.session, q.ctx.actor),
            )
            .order_by(AuditLog.created_at.desc())
            .limit(20)
        )
        accepted = (e.created_at for e in tests if (e.changes or {}).get("result") == "accepted")
        moments.append(next(accepted, None))
    known = [m if m.tzinfo else m.replace(tzinfo=UTC) for m in moments if m is not None]
    return max(known, default=None)


def channels_down(q: AttentionQuery) -> Iterator[AttentionItem]:
    """A channel by which nothing leaves the program: after the last message that arrived,
    one has been failing for ``DELAYED_AFTER``, and not because of its own address (a
    mistyped address or a person who blocked the bot is an item of the page, no alarm).
    There is no last day: silence after a failure does not mean that it works again."""
    now = utcnow()
    for channel in CHANNELS:
        here = (Delivery.club_id == q.ctx.club_id, Delivery.channel == channel)
        arrived = _worked(q, channel, now)
        failed = select(Delivery.created_at).where(
            *here,
            Delivery.status == DeliveryStatus.FAILED.value,
            Delivery.created_at < now - DELAYED_AFTER,
            Delivery.last_error.is_not(None),
            *(Delivery.last_error.not_like(f"{error}%") for error in OF_ONE_ADDRESS),
        )
        its_own = or_(*(Delivery.last_error.like(f"{error}%") for error in OF_THE_CHANNEL))
        if arrived is not None:
            # A letter refused for its words is tried again after the others have arrived:
            # only one written since then says something about the channel.
            failed = failed.where(
                Delivery.updated_at > arrived, or_(its_own, Delivery.created_at > arrived)
            )
        since = q.session.scalar(failed.order_by(Delivery.created_at).limit(1))
        if since is None:
            continue
        different = func.count(Delivery.recipient.distinct())
        people = q.session.scalar(failed.with_only_columns(different))
        if q.session.scalar(failed.where(its_own).limit(1)) is not None or (people or 0) > 1:
            yield AttentionItem(
                key=f"down:{channel}",
                occurrence="down",
                title=q.t.gettext("notifications.attention.down"),
                subject=q.t.gettext(f"notifications.attention.channel.{channel}"),
                since=q.day(since),
                tone=DANGER,
                href=f"/admin/notifications?status={DeliveryStatus.FAILED.value}",
                channel=channel,
            )


SOURCES = [
    AttentionSource(
        "notifications.delivery",
        "notifications.attention.title",
        deliveries,
        icon="bell",
        order=70,
        admin_right="admin.options",
        troubles=channels_down,
    )
]
