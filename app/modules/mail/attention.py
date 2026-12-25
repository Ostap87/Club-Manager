"""The mailboxes on «Потребує уваги» (``app/core/attention.py``): letters that failed or
wait too long, for those who may write from the mailbox, and the owner's mailboxes that
cannot connect. A mailbox is private: an administrator sees nothing of somebody else's."""

from __future__ import annotations

from collections.abc import Iterator
from datetime import timedelta

from sqlalchemy import and_, or_, select

from app.core.attention import (
    DANGER,
    FAILURES_SHOWN,
    WARNING,
    AttentionItem,
    AttentionQuery,
    AttentionSource,
)
from app.core.db import utcnow
from app.core.storage import storage_settings
from app.modules.mail.models import MailboxStatus, MailOutbox, OutboxStatus, ShareLevel
from app.modules.mail.service import (
    BY_HAND,
    OWNER,
    RESOURCE,
    MailService,
    mailbox_problem,
    outbox_view,
)
from app.modules.mail.sync import is_active

# Tries in a row (2, 5 and 15 minutes apart) before a mailbox that merely has no
# connection is worth a person's time; a refused password is at once.
LASTING_TRIES = 4
# A letter leaves within minutes; one that is still here after an hour is held up.
DELAYED_AFTER = timedelta(hours=1)
BROKEN = (
    MailboxStatus.AUTH.value,
    MailboxStatus.PASSWORD.value,
    MailboxStatus.ERROR.value,
)


def _service(q: AttentionQuery) -> MailService:
    return q.once("mail.service", lambda: MailService(q.session, q.ctx, storage_settings()))


def _to(addresses: list[str]) -> str:
    more = len(addresses) - 1
    return (addresses[0] if addresses else "") + (f" +{more}" if more > 0 else "")


def letters(q: AttentionQuery) -> Iterator[AttentionItem]:
    svc = _service(q)
    levels = svc.levels()
    boxes = {
        b.id: b for b in svc.mailboxes() if levels.get(b.id) in (OWNER, ShareLevel.WRITE.value)
    }
    if not boxes:
        return
    now = utcnow()
    rows = q.session.scalars(
        select(MailOutbox)
        .where(
            MailOutbox.club_id == q.ctx.club_id,
            MailOutbox.mailbox_id.in_(list(boxes)),
            or_(
                and_(
                    MailOutbox.status.in_(BY_HAND),
                    MailOutbox.updated_at >= now - FAILURES_SHOWN,
                ),
                and_(
                    MailOutbox.status.in_((OutboxStatus.QUEUED.value, OutboxStatus.SENDING.value)),
                    MailOutbox.created_at < now - DELAYED_AFTER,
                    # "Send again" has just put it back into the queue.
                    or_(MailOutbox.attempts > 0, MailOutbox.updated_at < now - DELAYED_AFTER),
                ),
            ),
        )
        .order_by(MailOutbox.created_at)
    )
    for o in rows:
        failed = o.status in BY_HAND
        paused = o.status == OutboxStatus.PAUSED.value
        kind = "paused" if paused else "failed" if failed else "delayed"
        problem = outbox_view(o, boxes[o.mailbox_id]).problem
        yield AttentionItem(
            key=o.id,
            # Sent again and failed again is another failure.
            occurrence=f"error:{o.updated_at.isoformat()}" if failed else "delayed",
            title=q.t.gettext(f"mail.attention.{kind}"),
            subject=_to(list(o.to_addrs or [])),
            detail=q.t.gettext(f"mail_error.hint.{problem.category}") if problem else "",
            since=q.day(o.created_at),
            tone=DANGER if failed else WARNING,
            href=f"/mail?mb={o.mailbox_id}",
            action_key="mail.attention.open",
        )


def mailboxes(q: AttentionQuery) -> Iterator[AttentionItem]:
    svc = _service(q)
    levels = svc.levels()
    for b in svc.mailboxes():
        if levels.get(b.id) != OWNER or b.status not in BROKEN:
            continue
        if b.status == MailboxStatus.ERROR.value and (b.attempts or 0) < LASTING_TRIES:
            continue
        problem = mailbox_problem(b)
        yield AttentionItem(
            key=b.id,
            # Not the reason: the same broken connection may give a different one each time.
            occurrence=b.status,
            title=q.t.gettext("mail.attention.mailbox"),
            subject=b.address,
            detail=q.t.gettext(f"mail_error.hint.{problem.category}") if problem else "",
            since=q.day(b.last_sync_at) if b.last_sync_at else None,
            tone=WARNING if b.status == MailboxStatus.ERROR.value else DANGER,
            href=f"/mail/mailboxes/{b.id}#mail-test",
            action_key="mail.attention.check",
        )


def receiving(q: AttentionQuery) -> Iterator[AttentionItem]:
    """No letters come: a mailbox of the owner's, or one shared with him, whose receiving is
    on, cannot be read. One notice for all of them, without an address. Of a mailbox he has
    no access to he hears nothing: its owner sees it on «Потребує уваги»."""
    broken = [
        b
        for b in _service(q).mailboxes()
        if b.sync_enabled
        and b.status in BROKEN
        and (b.status != MailboxStatus.ERROR.value or (b.attempts or 0) >= LASTING_TRIES)
        and is_active(q.session, b)
    ]
    if not broken:
        return
    problem = mailbox_problem(broken[0])
    since = [b.last_sync_at for b in broken if b.last_sync_at]
    yield AttentionItem(
        key="receiving",
        occurrence="broken",
        title=q.t.gettext("mail.attention.not_received"),
        subject=q.t.gettext("mail.attention.receiving"),
        detail=q.t.gettext(f"mail_error.hint.{problem.category}") if problem else "",
        since=q.day(min(since)) if since else None,
        tone=DANGER,
        href="/mail",
    )


SOURCES = [
    AttentionSource(
        "mail.letter",
        "mail.attention.letters",
        letters,
        icon="send",
        order=60,
        permissions=(RESOURCE,),
    ),
    AttentionSource(
        "mail.mailbox",
        "mail.attention.mailboxes",
        mailboxes,
        icon="mail",
        order=61,
        permissions=(RESOURCE,),
        troubles=receiving,
    ),
]
