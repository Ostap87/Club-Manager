"""Sending: from a confirmed broadcast to deliveries in the notifications' queue, and from
their fate back to the recipients.

How "never twice" is kept:

- a broadcast changes its state by a conditional UPDATE (:func:`claim`): of two workers,
  or of two presses of a button, one starts the sending. The recipients and their
  deliveries are written in the same transaction, so a stop in the middle leaves nothing
  half done and the next run starts from the beginning;
- the key of a delivery is the recipient and the channel (:func:`key_of`), unique in the
  queue;
- the next channel is tried only after the delivery on the previous one is over: failed
  for good, or taken back from the queue by a conditional UPDATE;
- a delivery cut off on its way out is never sent again by itself
  (:mod:`app.modules.notifications.guard`): its recipient is "unconfirmed".
"""

from __future__ import annotations

import logging
from collections.abc import Iterable
from dataclasses import dataclass, field
from datetime import UTC, date, datetime, timedelta
from typing import Any

from sqlalchemy import select, update
from sqlalchemy.orm import Session

from app.core.audit.service import actor_for, bind_actor, record
from app.core.clock import club_context, club_timezone, club_today
from app.core.config import get_settings
from app.core.context import Actor, ClubContext
from app.core.db import utcnow
from app.core.i18n import Translator, get_translator
from app.core.jobs import partly_failed
from app.core.models import STAFF_ROLES, Role, User
from app.core.modules.registry import ModuleAccess
from app.core.rbac.service import PermissionService
from app.core.ui import module_hidden
from app.modules.athletes.models import Athlete
from app.modules.broadcast import texts
from app.modules.broadcast.message_types import TEXT, MessageType, message_types
from app.modules.broadcast.models import (
    Broadcast,
    BroadcastRecipient,
    BroadcastStatus,
    RecipientStatus,
)
from app.modules.broadcast.people import Person, mark, people_of
from app.modules.broadcast.sources import GROUPS, SEGMENTS, SENSITIVE, Sources
from app.modules.notifications.cabinet import PREFIX
from app.modules.notifications.delivery import Recipient, dedup_key, member_role, queue
from app.modules.notifications.guard import INTERRUPTED
from app.modules.notifications.messages import Rendered
from app.modules.notifications.models import Channel, Delivery, DeliveryStatus

log = logging.getLogger("scm.broadcast")

MODULE = "broadcast"
RESOURCE = "broadcast"
CREATE = f"{RESOURCE}.create"
# Delivery.kind: to an account of a cabinet, and to a contact without one.
KIND_ACCOUNT = f"{PREFIX}broadcast"
KIND_CONTACT = "broadcast"
KINDS = (KIND_ACCOUNT, KIND_CONTACT)
# After this many attempts the next channel is tried instead of waiting for hours.
TRIES_BEFORE_FALLBACK = 2
# A broadcast the server could not send in time (it was off) is not sent a day later.
LATE = timedelta(hours=24)

NOT_CURRENT = "Broadcast delivery superseded"
NO_RIGHTS = "Access revoked"
NO_PERSON = "Recipient no longer available"
EXPIRED = "Message no longer relevant"
TOO_LATE = "Not sent in time"

_WAITING = (DeliveryStatus.QUEUED.value, DeliveryStatus.FAILED.value)


def key_of(recipient_id: str, channel: str) -> str:
    return dedup_key("broadcast", recipient_id, channel)


def aware(value: datetime | None) -> datetime | None:
    return value.replace(tzinfo=UTC) if value is not None and value.tzinfo is None else value


def claim(
    session: Session, b: Broadcast, before: Iterable[BroadcastStatus], after: BroadcastStatus
) -> bool:
    """Move the broadcast to another state; False when somebody else already did."""
    done = session.execute(
        update(Broadcast)
        .where(
            Broadcast.id == b.id,
            Broadcast.deleted_at.is_(None),
            Broadcast.status.in_([s.value for s in before]),
        )
        .values(status=after.value, updated_at=utcnow())
        .execution_options(synchronize_session=False)
    )
    session.refresh(b)
    return bool(done.rowcount == 1)  # type: ignore[attr-defined]


# ---- the sender ---------------------------------------------------------------------------


@dataclass
class Sender:
    """Who a broadcast is sent by, with the rights the person has now."""

    ctx: ClubContext
    perms: PermissionService
    sources: Sources


def sender_of(session: Session, b: Broadcast) -> Sender | None:
    """The sender's context; None when the person may not send any more: the account or
    the right is gone, or the module is off or hidden for the person."""
    if b.sender_id is None:
        return None
    user = session.get(User, b.sender_id)
    if user is None or not user.is_active or user.deleted_at is not None:
        return None
    # The super-administrator's flag gives the rights in every club, with or without a row
    # there (as in ``AuthService.resolve``).
    role = Role.ADMIN if user.is_superadmin else member_role(session, b.club_id, user.id)
    if role is None or role.value not in STAFF_ROLES:
        return None
    actor = Actor(user.id, user.display_name, b.club_id, role, is_superadmin=user.is_superadmin)
    perms = PermissionService(session, actor)
    if (
        not ModuleAccess(session, b.club_id).is_enabled(MODULE, role)
        or module_hidden(session, actor, MODULE)
        or not perms.can(CREATE)
    ):
        return None
    ctx = club_context(session, b.club_id, actor)
    return Sender(ctx, perms, Sources(session, ctx, perms))


# ---- the text for one person ----------------------------------------------------------------


@dataclass
class Writer:
    """Fills in the text for one person after another."""

    session: Session
    b: Broadcast
    kind: MessageType
    t: Translator
    day: date
    groups: dict[str, tuple[str, set[str]]] = field(default_factory=dict)

    def group_names(self, athlete_ids: Iterable[str]) -> str:
        ids = set(athlete_ids)
        return ", ".join(name for name, members in self.groups.values() if members & ids)

    def values(self, athletes: list[Athlete]) -> dict[str, str]:
        return {
            texts.NAME: ", ".join(dict.fromkeys(a.first_name for a in athletes)),
            texts.GROUP: self.group_names(a.id for a in athletes),
            texts.DATE: texts.show_date(self.b.text_date or self.day),
        }

    def write(self, athletes: list[Athlete], recipient: BroadcastRecipient | None) -> Rendered:
        values = self.values(athletes)
        title = " ".join(texts.fill(self.t, self.b.title, values).split())[:200]
        body = texts.fill(self.t, self.b.text, values)
        if self.kind.body is not None:
            body = self.kind.body(self.session, self.b, recipient, body)
        return Rendered(title=title, body=body)


def writer_for(session: Session, b: Broadcast, sources: Sources, kind: MessageType) -> Writer:
    # "Today" of the text is the day the sending began, also for a repeat a day later.
    began = aware(b.started_at) or aware(b.scheduled_at)
    zone = club_timezone(session, b.club_id)
    day = began.astimezone(zone).date() if began else sources.ctx.today()
    t = get_translator(get_settings().default_locale)
    w = Writer(session, b, kind, t, day)
    if texts.GROUP in texts.used(t, f"{b.title}\n{b.text}"):
        # Named after the chosen groups; without them, after the person's own.
        w.groups = sources.group_members((b.selection or {}).get(GROUPS) or None)
    return w


# ---- putting into the queue -------------------------------------------------------------------


def _text(w: Writer, r: BroadcastRecipient, person: Person, channel: str) -> Rendered:
    rendered = w.write(person.athletes, r)
    if channel == Channel.EMAIL.value and person.user_id is None:
        note = w.t.gettext("broadcast.mail.contact_note")
        rendered = Rendered(rendered.title, f"{rendered.body}\n\n{note}")
    return rendered


def _queue(
    session: Session, w: Writer, r: BroadcastRecipient, person: Person, channel: str
) -> Delivery | None:
    """One delivery of ``r`` on ``channel``; None when there is one already."""
    rendered = _text(w, r, person, channel)
    link = w.kind.link(session, w.b, r) if w.kind.link is not None else None
    return queue(
        session,
        club_id=w.b.club_id,
        kind=KIND_ACCOUNT if person.user_id else KIND_CONTACT,
        recipient=Recipient(channel, person.addresses[channel], user_id=person.user_id),
        rendered=rendered,
        key=key_of(r.id, channel),
        path=link,
        athlete_id=person.athletes[0].id,
    )


def _send_by(
    session: Session, w: Writer, r: BroadcastRecipient, person: Person, channels: Iterable[str]
) -> bool:
    """Put the recipient's message on the first of ``channels`` the person has. A channel
    used before (an earlier attempt that failed) gets its own delivery back into the
    queue; one that is sent, waiting or on its way is taken as it is, never doubled."""
    for channel in channels:
        if channel not in person.addresses:
            continue
        d = _queue(session, w, r, person, channel)
        if d is None:
            d = session.scalar(
                select(Delivery)
                .where(Delivery.dedup_key == key_of(r.id, channel))
                .execution_options(populate_existing=True)
            )
            if d is None:
                continue
            _again(session, d, person, _text(w, r, person, channel))
        session.flush()
        r.channel, r.delivery_id = channel, d.id
        r.status = RecipientStatus.PENDING.value
        return True
    return False


def _again(session: Session, d: Delivery, person: Person, rendered: Rendered) -> None:
    """Back into the queue, if it is over and unsent; the address and the text are those
    of today (one of a parent's two children may not be meant any more)."""
    session.execute(
        update(Delivery)
        .where(
            Delivery.id == d.id,
            Delivery.status.in_([DeliveryStatus.FAILED.value, DeliveryStatus.CANCELLED.value]),
        )
        .values(
            status=DeliveryStatus.QUEUED.value,
            kind=KIND_ACCOUNT if person.user_id else KIND_CONTACT,
            recipient=person.addresses[d.channel],
            recipient_user_id=person.user_id,
            title=rendered.title,
            body=rendered.body,
            attempts=0,
            last_error=None,
            next_attempt_at=None,
        )
        .execution_options(synchronize_session=False)
    )
    session.refresh(d)


# ---- release ---------------------------------------------------------------------------------


def release(
    session: Session, b: Broadcast, sender: Sender, kind: MessageType, now: datetime
) -> int:
    """Write the recipients of a broadcast that was just claimed (its state is "sending")
    and queue a delivery for each. The caller commits; until then nothing is sent.

    The people are worked out anew: whoever left, paid the debt or lost the certificate's
    term since the confirmation is not told. Nobody the sender did not see on the last
    step is added."""
    today = sender.ctx.today()
    seen = set(b.confirmed or [])
    ids = [i for i in sender.sources.athlete_ids(b.selection) if i in seen]
    people = people_of(
        session,
        b.club_id,
        ids,
        audience=b.audience,
        about_money=b.about_money,
        today=today,
    )
    b.started_at = now
    w = writer_for(session, b, sender.sources, kind)
    queued: list[tuple[BroadcastRecipient, Person]] = []
    without = 0
    for person in people:
        r = BroadcastRecipient(
            club_id=b.club_id,
            broadcast_id=b.id,
            person_key=person.key,
            relation=person.relation,
            user_id=person.user_id,
            athlete_ids=person.athlete_ids,
            status=RecipientStatus.NO_CHANNEL.value,
        )
        session.add(r)
        session.flush()
        if _send_by(session, w, r, person, b.channels):
            queued.append((r, person))
        else:
            without += 1
    _log_sending(session, b, sender, w.t, queued, without)
    if not queued:
        _finish(session, b, now)
    return len(queued)


def _log_sending(
    session: Session,
    b: Broadcast,
    sender: Sender,
    t: Translator,
    queued: list[tuple[BroadcastRecipient, Person]],
    without: int,
    again: bool = False,
) -> None:
    """The change log: who sent, to whom and to how many; and one entry per athlete. An
    athlete's entry says nothing about how the athlete was chosen (a debt, health)."""
    counts: dict[str, int] = {}
    for r, _p in queued:
        counts[str(r.channel)] = counts.get(str(r.channel), 0) + 1
    changes: dict[str, Any] = {
        "recipients": [None, sender.sources.label(t, b.selection)],
        "recipients_count": [None, len(queued)],
        "without_channel": [None, without],
        "by_channel": [
            None,
            ", ".join(
                f"{t.gettext(f'broadcast.channel.{c}')}: {n}" for c, n in sorted(counts.items())
            ),
        ],
    }
    if again:
        record(session, "broadcast_retried", "broadcast", b.id, club_id=b.club_id, changes=changes)
    else:
        record(session, "broadcast_sent", "broadcast", b.id, club_id=b.club_id, changes=changes)
    told: dict[str, list[str]] = {}
    for r, p in queued:
        for athlete_id in p.athlete_ids:
            to = t.gettext(f"broadcast.relation.{r.relation}")
            told.setdefault(athlete_id, []).append(
                f"{to}: {t.gettext(f'broadcast.channel.{r.channel}')}"
            )
    for athlete_id, lines in told.items():
        record(
            session,
            "broadcast_sent",
            "athlete",
            athlete_id,
            club_id=b.club_id,
            changes={"broadcast_to": [None, ", ".join(dict.fromkeys(lines))]},
        )


def _finish(session: Session, b: Broadcast, now: datetime) -> None:
    if claim(session, b, [BroadcastStatus.SENDING], BroadcastStatus.DONE):
        b.finished_at = now


# ---- what became of it -------------------------------------------------------------------------


def _find(
    session: Session, r: BroadcastRecipient, people: list[Person], d: Delivery | None
) -> Person | None:
    """The person of a recipient among ``people`` worked out now: by the key, else by the
    address of the recipient's delivery ``d``. A contact's key names one athlete's card, so
    a parent of two debtors has another key once the first child's debt is paid."""
    same = next((p for p in people if p.key == r.person_key), None)
    if same is not None or d is None or d.channel == Channel.IN_APP.value:
        return same
    address = mark(d.channel, d.recipient)
    found = [p for p in people if p.relation == r.relation and address in p.marks]
    if not found:
        return None
    taken = _keys(session, r.broadcast_id)
    return next((p for p in found if p.key not in taken), None)


def _keys(session: Session, broadcast_id: str) -> set[str]:
    """The keys of all recipients of a broadcast."""
    return set(
        session.scalars(
            select(BroadcastRecipient.person_key).where(
                BroadcastRecipient.broadcast_id == broadcast_id
            )
        )
    )


class _Reached:
    """Who has the message, or may have it: a repeat never goes to them again, also when
    they are known under another key by now (a parent who got an account since)."""

    def __init__(self, session: Session, b: Broadcast) -> None:
        self.rows = _rows(
            session,
            b,
            RecipientStatus.SENT,
            RecipientStatus.PENDING,
            RecipientStatus.UNCONFIRMED,
        )
        self.marks: dict[str, set[str]] = {}
        deliveries = _deliveries(session, self.rows)
        for r in self.rows:
            found = {f"u:{r.user_id}"} if r.user_id else set()
            d = deliveries.get(r.delivery_id or "")
            if d is not None and d.channel != Channel.IN_APP.value:
                found.add(mark(d.channel, d.recipient))
            self.marks[r.id] = found

    def has(self, r: BroadcastRecipient, person: Person) -> bool:
        """The person is one of the others who were reached."""
        return any(found & person.marks for i, found in self.marks.items() if i != r.id)

    def at(self, r: BroadcastRecipient, person: Person, channel: str) -> bool:
        """Another recipient has the message at the address ``person`` has on ``channel``."""
        if channel == Channel.IN_APP.value or channel not in person.addresses:
            return False
        address = mark(channel, person.addresses[channel])
        return any(address in found for i, found in self.marks.items() if i != r.id)

    def side(self, r: BroadcastRecipient) -> bool:
        """Somebody else of the same side (the other parent) was reached for one of the
        same athletes: then an unknown person there may well be that one."""
        mine = set(r.athlete_ids)
        return any(
            o.id != r.id and o.relation == r.relation and mine & set(o.athlete_ids)
            for o in self.rows
        )


def _again_to(
    session: Session,
    r: BroadcastRecipient,
    people: list[Person],
    taken: set[str],
    reached: _Reached,
    d: Delivery | None,
) -> Person | None:
    """Whom a repeat for ``r`` goes to. ``taken``: the keys of all recipients; ``d``: the
    delivery that failed. A person known under another key since (a parent whose e-mail was
    added, or who got an account) is found by the address or by the athlete, when it cannot
    be somebody who has the message."""
    same = _find(session, r, people, d)
    if same is not None:
        return None if reached.has(r, same) else same
    if reached.side(r):
        return None
    mine = set(r.athlete_ids)
    return next(
        (
            p
            for p in people
            if p.relation == r.relation
            and mine & set(p.athlete_ids)
            and p.key not in taken
            and not reached.has(r, p)
        ),
        None,
    )


def _people(
    session: Session,
    b: Broadcast,
    rows: Iterable[BroadcastRecipient],
    sender: Sender,
    *,
    chosen: bool = True,
) -> list[Person]:
    """The people of ``rows`` as they are today, about the athletes the sender sees and
    (``chosen``) who still belong to the selection: whoever paid the debt is not told."""
    ids = sender.sources.seen(i for r in rows for i in r.athlete_ids)
    if chosen:
        now = set(sender.sources.athlete_ids(b.selection or {}))
        ids = [i for i in ids if i in now]
    return people_of(
        session,
        b.club_id,
        ids,
        audience=b.audience,
        about_money=b.about_money,
        today=club_today(session, b.club_id),
    )


def _rows(session: Session, b: Broadcast, *statuses: RecipientStatus) -> list[BroadcastRecipient]:
    return list(
        session.scalars(
            select(BroadcastRecipient)
            .where(
                BroadcastRecipient.broadcast_id == b.id,
                BroadcastRecipient.status.in_([s.value for s in statuses]),
            )
            .order_by(BroadcastRecipient.id)
        )
    )


def _deliveries(session: Session, rows: list[BroadcastRecipient]) -> dict[str, Delivery]:
    ids = [r.delivery_id for r in rows if r.delivery_id]
    found: dict[str, Delivery] = {}
    for i in range(0, len(ids), 500):
        for d in session.scalars(
            select(Delivery)
            .where(Delivery.id.in_(ids[i : i + 500]))
            .execution_options(populate_existing=True)
        ):
            found[d.id] = d
    return found


def _take_back(session: Session, delivery_ids: Iterable[str], reason: str) -> set[str]:
    """Take deliveries out of the queue; the ids of those that were still there."""
    out = set()
    for delivery_id in delivery_ids:
        done = session.execute(
            update(Delivery)
            .where(Delivery.id == delivery_id, Delivery.status.in_(_WAITING))
            .values(status=DeliveryStatus.CANCELLED.value, last_error=reason, next_attempt_at=None)
            .execution_options(synchronize_session=False)
        )
        if done.rowcount == 1:  # type: ignore[attr-defined]
            out.add(delivery_id)
    return out


def progress(session: Session, b: Broadcast, now: datetime) -> None:
    """Bring the recipients up to date with the queue and try the next channel for those
    the current one did not reach. The caller commits."""
    pending = _rows(session, b, RecipientStatus.PENDING)
    deliveries = _deliveries(session, pending)
    over: list[BroadcastRecipient] = []  # the current channel is done with, unsent
    for r in pending:
        d = deliveries.get(r.delivery_id or "")
        if d is None:
            r.status = RecipientStatus.FAILED.value
        elif d.status == DeliveryStatus.SENT.value:
            r.status, r.sent_at = RecipientStatus.SENT.value, d.sent_at
        elif d.status == DeliveryStatus.FAILED.value and d.next_attempt_at is None:
            if d.last_error == INTERRUPTED:
                r.status = RecipientStatus.UNCONFIRMED.value
            else:
                over.append(r)
        elif d.status == DeliveryStatus.CANCELLED.value or (
            d.status == DeliveryStatus.FAILED.value
            and d.attempts >= TRIES_BEFORE_FALLBACK
            and _after(b, r.channel)
        ):
            over.append(r)
    for r in [r for r in over if deliveries[str(r.delivery_id)].last_error == TOO_LATE]:
        r.status = RecipientStatus.CANCELLED.value  # by the next channel it is as late
        over.remove(r)
    if over and b.status == BroadcastStatus.SENDING.value:
        _next_channel(session, b, over, deliveries)
    elif over:  # stopped by hand
        for r in over:
            r.status = RecipientStatus.CANCELLED.value
    session.flush()
    if b.status == BroadcastStatus.SENDING.value and not _rows(session, b, RecipientStatus.PENDING):
        _finish(session, b, now)


def _after(b: Broadcast, channel: str | None) -> list[str]:
    """The fallback channels after ``channel``."""
    channels = list(b.channels or [])
    return channels[channels.index(channel) + 1 :] if channel in channels else []


def _next_channel(
    session: Session, b: Broadcast, rows: list[BroadcastRecipient], deliveries: dict[str, Delivery]
) -> None:
    sender = sender_of(session, b)
    kind = message_types(session, sender.ctx).get(b.message_type) if sender else None
    if sender is None or kind is None:
        _take_back(session, [r.delivery_id for r in rows if r.delivery_id], NO_RIGHTS)
        for r in rows:
            r.status = RecipientStatus.CANCELLED.value
        return
    if kind.expired is not None and kind.expired(session, b):
        _take_back(session, [r.delivery_id for r in rows if r.delivery_id], EXPIRED)
        for r in rows:
            r.status = RecipientStatus.CANCELLED.value
        return
    people = _people(session, b, rows, sender)
    w = writer_for(session, b, sender.sources, kind)
    reached = _Reached(session, b)
    for r in rows:
        d = deliveries[str(r.delivery_id)]
        person = _find(session, r, people, d)
        waiting = d.status == DeliveryStatus.FAILED.value and d.next_attempt_at is not None
        fallback = [
            c
            for c in _after(b, r.channel)
            if person and c in person.addresses and not reached.at(r, person, c)
        ]
        if waiting and person is not None and not fallback:
            continue  # nothing else to try: the queue goes on trying this channel
        if waiting and not _take_back(session, [d.id], NOT_CURRENT):
            continue  # a worker is sending it at this moment
        if person is not None:
            r.person_key, r.user_id, r.athlete_ids = person.key, person.user_id, person.athlete_ids
        if person is None:
            r.status = RecipientStatus.CANCELLED.value
        elif not _send_by(session, w, r, person, fallback):
            r.status = RecipientStatus.FAILED.value
        elif r.channel != Channel.IN_APP.value:
            reached.marks[r.id] = {mark(str(r.channel), person.addresses[str(r.channel)])}


# ---- by a person's decision ------------------------------------------------------------------


def stop(session: Session, b: Broadcast) -> int:
    """Take what is not sent yet out of the queue (the broadcast is "cancelled" already);
    how many people will not get it. What is on its way at this moment goes."""
    rows = _rows(session, b, RecipientStatus.PENDING)
    stopped = _take_back(session, [r.delivery_id for r in rows if r.delivery_id], NOT_CURRENT)
    for r in rows:
        if r.delivery_id in stopped:
            r.status = RecipientStatus.CANCELLED.value
    return len(stopped)


UNDELIVERED = (RecipientStatus.FAILED, RecipientStatus.NO_CHANNEL, RecipientStatus.CANCELLED)


def retry(
    session: Session, b: Broadcast, sender: Sender, kind: MessageType, *, unconfirmed: bool
) -> int:
    """Send again to those who did not get it (the broadcast was just claimed back to
    "sending"). ``unconfirmed``: also to those who may have got it. Whoever has it is
    never touched; the addresses are read anew, starting from the first channel."""
    wanted = (*UNDELIVERED, RecipientStatus.UNCONFIRMED) if unconfirmed else UNDELIVERED
    rows = _rows(session, b, *wanted)
    people = _people(session, b, rows, sender)
    deliveries = _deliveries(session, rows)
    taken = _keys(session, b.id)
    reached = _Reached(session, b)
    w = writer_for(session, b, sender.sources, kind)
    queued: list[tuple[BroadcastRecipient, Person]] = []
    without = 0
    for r in rows:
        d = deliveries.get(r.delivery_id or "")
        person = _again_to(session, r, people, taken, reached, d)
        if person is None:
            continue  # nobody to tell any more: what became of the first try stays
        taken.add(person.key)
        r.person_key, r.user_id, r.athlete_ids = person.key, person.user_id, person.athlete_ids
        channels = [c for c in b.channels if c in person.addresses]
        if not channels:
            r.status = RecipientStatus.NO_CHANNEL.value
            without += 1
        elif _send_by(session, w, r, person, channels):
            queued.append((r, person))
    session.flush()
    _log_sending(session, b, sender, w.t, queued, without, again=True)
    return len(queued)


# ---- right before sending ------------------------------------------------------------------------


def check(session: Session, d: Delivery) -> str | None:
    """The guard of the notifications' queue: why this delivery must not go out now."""
    r = session.scalar(select(BroadcastRecipient).where(BroadcastRecipient.delivery_id == d.id))
    b = session.get(Broadcast, r.broadcast_id) if r is not None else None
    if r is None or b is None or r.status != RecipientStatus.PENDING.value:
        return NOT_CURRENT
    session.refresh(b)
    if b.deleted_at is not None or b.status != BroadcastStatus.SENDING.value:
        return NOT_CURRENT
    # Every try, pause and repeat touches the row: a day without any means that the server
    # was off. Whoever wrote the message decides whether it still says something.
    touched = aware(d.updated_at)
    if touched is not None and utcnow() - touched > LATE:
        return TOO_LATE
    sender = sender_of(session, b)
    if sender is None or not sender.sources.allowed(b.selection or {}):
        return NO_RIGHTS
    if b.message_type != TEXT:
        own = message_types(session, sender.ctx).get(b.message_type)
        if own is None:
            return NO_RIGHTS  # its module was switched off while the text waited
        if own.expired is not None and own.expired(session, b):
            return EXPIRED
    # Working out a list of debtors for every message costs a query or two; the other
    # selections do not say anything that must be true at this very moment.
    sensitive = any(s in SENSITIVE for s in (b.selection or {}).get(SEGMENTS) or [])
    person = _find(session, r, _people(session, b, [r], sender, chosen=sensitive), d)
    if person is None or person.addresses.get(d.channel) != d.recipient:
        return NO_PERSON
    if set(person.athlete_ids) != set(r.athlete_ids):
        # One of the children is not meant any more: the text must not name that child.
        kind = message_types(session, sender.ctx).get(b.message_type)
        if kind is None:
            return NO_RIGHTS
        r.athlete_ids = person.athlete_ids
        rendered = _text(writer_for(session, b, sender.sources, kind), r, person, d.channel)
        d.title, d.body, d.athlete_id = rendered.title, rendered.body, person.athletes[0].id
        session.flush()
    return None


# ---- the job ----------------------------------------------------------------------------


def _cancel_unsent(session: Session, b: Broadcast, reason: str, now: datetime) -> None:
    if claim(session, b, [BroadcastStatus.SCHEDULED], BroadcastStatus.CANCELLED):
        b.reason, b.finished_at = reason, now
        record(
            session,
            "broadcast_cancelled",
            "broadcast",
            b.id,
            club_id=b.club_id,
            changes={"reason": [None, reason]},
        )


def _start_scheduled(session: Session, b: Broadcast, now: datetime) -> None:
    due = aware(b.scheduled_at)
    if due is not None and now - due > LATE:
        _cancel_unsent(session, b, "missed", now)
        return
    sender = sender_of(session, b)
    kind = message_types(session, sender.ctx).get(b.message_type) if sender else None
    if sender is None or kind is None or not sender.sources.allowed(b.selection or {}):
        _cancel_unsent(session, b, "no_rights", now)
        return
    if kind.check is not None and kind.check(session, sender.ctx, b):
        _cancel_unsent(session, b, "too_late", now)
        return
    if not claim(session, b, [BroadcastStatus.SCHEDULED], BroadcastStatus.SENDING):
        return  # another worker, or somebody cancelled it
    # The log names the person who scheduled it, not the server.
    before = actor_for(session)
    bind_actor(session, sender.ctx.actor)
    try:
        release(session, b, sender, kind, now)
        session.flush()
    finally:
        bind_actor(session, before)


def run(session: Session, now: datetime | None = None) -> None:
    """The job: start what is due, follow what is on its way. Commits after each."""
    now = now or utcnow()
    due = session.scalars(
        select(Broadcast.id)
        .where(
            Broadcast.status == BroadcastStatus.SCHEDULED.value,
            Broadcast.scheduled_at <= now,
            Broadcast.deleted_at.is_(None),
        )
        .order_by(Broadcast.scheduled_at.nulls_first(), Broadcast.id)
    ).all()
    for broadcast_id in due:
        _one(session, broadcast_id, _start_scheduled, now)
    waiting = select(BroadcastRecipient.broadcast_id).where(
        BroadcastRecipient.status == RecipientStatus.PENDING.value
    )
    going = session.scalars(
        select(Broadcast.id)
        .where((Broadcast.status == BroadcastStatus.SENDING.value) | Broadcast.id.in_(waiting))
        .order_by(Broadcast.id)
    ).all()
    for broadcast_id in going:
        _one(session, broadcast_id, progress, now)


def _one(session: Session, broadcast_id: str, step: Any, now: datetime) -> None:
    """One broken broadcast must not stop the others."""
    try:
        b = session.get(Broadcast, broadcast_id)
        if b is not None:
            session.refresh(b)
        if b is not None and ModuleAccess(session, b.club_id).is_enabled(MODULE):
            step(session, b, now)
        session.commit()
    except Exception as e:
        session.rollback()
        log.error("Broadcast %s: %s failed: %s", broadcast_id, step.__name__, type(e).__name__)
        partly_failed(e)
