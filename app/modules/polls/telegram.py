"""Polls in Telegram: sending, answers and closing.

* A **named** poll is Telegram's own poll (``sendPoll`` with ``is_anonymous: false``):
  the update ``poll_answer`` tells the bot who chose what. An empty choice means the vote
  was taken back.
* An **anonymous** poll cannot be Telegram's own: the bot would get totals only, and
  nobody could tell that the same athlete has answered in the cabinet as well. It goes as
  a message with buttons (one choice); a press (``callback_query``) is counted by
  ``voting`` and the choice is linked to nobody. With several choices a press of a button
  is not enough, so the ordinary message with a link to the cabinet goes instead
  (:func:`in_chat` is false).

Every message is for one athlete: a parent of two gets two, each with the child's name. A
message can be forwarded and others may answer the copy, so an answer counts only when it
comes from the person of the private chat it was sent to.

The text of the broadcast goes through the notifications' queue as any broadcast; the
job (:mod:`.jobs`) sends the poll to the chats that have got it. Updates are read by the
notifications' poll loop. Both run once a minute.
"""

from __future__ import annotations

import logging
from collections.abc import Callable
from datetime import datetime, timedelta
from typing import Any

from sqlalchemy import select
from sqlalchemy.exc import OperationalError
from sqlalchemy.orm import Session

from app.core.clock import club_today
from app.core.config import get_settings
from app.core.db import utcnow
from app.core.errors import ValidationFailed
from app.core.modules.registry import ModuleAccess
from app.modules.athletes.models import Athlete
from app.modules.broadcast.models import Broadcast, BroadcastRecipient
from app.modules.broadcast.people import Person, mark, people_of
from app.modules.notifications.channels import TelegramChannel
from app.modules.notifications.delivery import channels_for
from app.modules.notifications.models import Channel, Delivery, DeliveryStatus
from app.modules.notifications.settings import get_notify_settings
from app.modules.notifications.telegram import TelegramUpdate, UpdateHandler
from app.modules.polls.models import Poll, PollChannel, PollMessage, PollRecipient, PollStatus
from app.modules.polls.service import apart
from app.modules.polls.voting import LATE, aware, cast_vote, is_open, retract

log = logging.getLogger("scm.polls")

MODULE = "polls"
TELEGRAM_QUESTION_MAX = 300
CALLBACK = "poll:"  # poll:<message row>:<position>, 34 bytes at most (Telegram allows 64)
# ``close_date`` may be 5 to 2 628 000 seconds ahead; a later deadline is the job's.
CLOSE_MIN = timedelta(seconds=30)
CLOSE_MAX = timedelta(seconds=2_628_000) - timedelta(hours=1)
CLOSE_BATCH = 100  # messages closed in one run
CLOSE_ATTEMPTS = 1440  # one a minute: a day
SEND_BATCH = 300  # messages sent in one run
VOTE_ATTEMPTS = 3  # each waits for a busy database
COPIES = 3  # of a message with buttons that Telegram may have got
SEND_ATTEMPTS = 120  # one a minute; the poll waits in the cabinet all the same
FAILURES_IN_A_ROW = 3  # Telegram is unreachable: the next run goes on


def in_chat(poll: Poll) -> bool:
    """The poll is answered in the chat itself, not by a link to the cabinet."""
    return not (poll.anonymous and poll.multiple)


def _question(poll: Poll, athlete: Athlete, with_name: bool) -> str:
    text = f"{athlete.short_name}: {poll.question}" if with_name else poll.question
    return text[:TELEGRAM_QUESTION_MAX]


def bot(session: Session) -> TelegramChannel | None:
    """The installation's bot; None in the development mode or without a token."""
    s = get_settings()
    channels = channels_for(session, get_notify_settings(), s.env, app_settings=s)
    channel = channels[Channel.TELEGRAM.value]
    return channel if isinstance(channel, TelegramChannel) and channel.configured else None


def _reached(session: Session, poll: Poll) -> dict[str, list[str]]:
    """Private chat -> athletes: whom the broadcast itself has reached in Telegram."""
    found: dict[str, list[str]] = {}
    for athlete_ids, chat_id in session.execute(
        select(BroadcastRecipient.athlete_ids, Delivery.recipient)
        .join(Delivery, Delivery.id == BroadcastRecipient.delivery_id)
        .where(
            BroadcastRecipient.club_id == poll.club_id,
            BroadcastRecipient.broadcast_id == poll.broadcast_id,
            Delivery.channel == Channel.TELEGRAM.value,
            Delivery.status == DeliveryStatus.SENT.value,
        )
        .order_by(BroadcastRecipient.id)
    ):
        ids = found.setdefault(chat_id, [])
        ids.extend(i for i in athlete_ids if i not in ids)
    return found


def _plan(session: Session, poll: Poll) -> list[tuple[PollMessage, Athlete, bool]]:
    """What is still to be sent for the poll; the rows of new messages are written (and
    committed) first: a press of a button names the row."""
    chats = _reached(session, poll)
    rows = {
        (r.chat_id, r.athlete_id): r
        for r in session.scalars(
            select(PollMessage).where(
                PollMessage.club_id == poll.club_id, PollMessage.poll_id == poll.id
            )
        )
    }
    athletes = {
        a.id: a
        for a in session.scalars(
            select(Athlete)
            .join(PollRecipient, PollRecipient.athlete_id == Athlete.id)
            .where(PollRecipient.poll_id == poll.id, Athlete.deleted_at.is_(None))
        )
    }
    own = {
        chat
        for athlete_ids, relation, chat in session.execute(
            select(BroadcastRecipient.athlete_ids, BroadcastRecipient.relation, Delivery.recipient)
            .join(Delivery, Delivery.id == BroadcastRecipient.delivery_id)
            .where(BroadcastRecipient.broadcast_id == poll.broadcast_id)
        )
        if relation == "self" and len(athlete_ids) == 1
    }
    out = []
    for chat_id, ids in chats.items():
        for athlete_id in ids:
            if athlete_id not in athletes:
                continue
            row = rows.get((chat_id, athlete_id))
            if row is None:
                row = PollMessage(
                    club_id=poll.club_id, poll_id=poll.id, athlete_id=athlete_id, chat_id=chat_id
                )
                session.add(row)
            waiting = row.message_id is None and row.live is not False
            if waiting and (poll.anonymous or not row.unconfirmed):
                out.append((row, athletes[athlete_id], chat_id not in own or len(ids) > 1))
    session.commit()
    return sorted(out, key=lambda item: item[0].attempts)


def _person(session: Session, poll: Poll, row: PollMessage) -> Person | None:
    """Who has the chat of the message today, if that person may still answer for the
    athlete: the chat may be unlinked since, the cabinet closed, the child grown up."""
    b = session.get(Broadcast, poll.broadcast_id)
    if b is None:
        return None
    # The children of one parent together: they may know the parent by different contacts.
    ids = session.scalars(
        select(PollMessage.athlete_id).where(
            PollMessage.poll_id == poll.id, PollMessage.chat_id == row.chat_id
        )
    ).all()
    people = people_of(
        session,
        poll.club_id,
        ids,
        audience=b.audience,
        about_money=b.about_money,
        today=club_today(session, poll.club_id),
    )
    chat = mark(Channel.TELEGRAM.value, row.chat_id)
    return next((p for p in people if chat in p.marks and row.athlete_id in p.athlete_ids), None)


def _may_send(session: Session, poll: Poll, row: PollMessage) -> bool:
    person = _person(session, poll, row)
    return person is not None and person.addresses.get(Channel.TELEGRAM.value) == row.chat_id


def send_polls(session: Session, channel: TelegramChannel, now: datetime) -> int:
    """Send the open polls after the messages of their broadcasts: one per athlete and
    private chat, once. Commits after each; what failed is tried again in a minute."""
    ids = session.scalars(
        select(Poll.id)
        .where(
            Poll.status == PollStatus.OPEN.value, Poll.closes_at > now, Poll.deleted_at.is_(None)
        )
        .order_by(Poll.id)
    ).all()
    sent = failures = 0
    for poll_id in ids:
        with apart(session, poll_id):
            poll = session.get_one(Poll, poll_id)
            if not in_chat(poll) or not ModuleAccess(session, poll.club_id).is_enabled(MODULE):
                continue
            for row, athlete, with_name in _plan(session, poll):
                if sent >= SEND_BATCH or failures >= FAILURES_IN_A_ROW:
                    return sent
                session.refresh(poll)
                if not is_open(poll, utcnow()):
                    break  # closed by hand meanwhile
                if not _may_send(session, poll, row):
                    row.live = False
                    session.commit()
                    continue
                row.unconfirmed = True
                session.commit()  # nothing is held while Telegram is being called
                if _send(channel, poll, row, athlete, with_name, now):
                    sent, failures = sent + 1, 0
                elif row.live:  # not a chat that refuses: Telegram itself does not answer
                    failures += 1
                session.commit()
    return sent


def _send(
    channel: TelegramChannel,
    poll: Poll,
    row: PollMessage,
    athlete: Athlete,
    with_name: bool,
    now: datetime,
) -> bool:
    question = _question(poll, athlete, with_name)
    if poll.anonymous:
        buttons = [(text, f"{CALLBACK}{row.id}:{i}") for i, text in enumerate(poll.options)]
        result, message = channel.send_buttons(row.chat_id, question, buttons)
    else:
        closes = aware(poll.closes_at)
        row.self_closing = CLOSE_MIN <= closes - now <= CLOSE_MAX
        result, message = channel.send_poll(
            row.chat_id,
            question,
            poll.options,
            multiple=poll.multiple,
            close_date=int(closes.timestamp()) if row.self_closing else None,
        )
    if not result.ok:
        row.attempts += 1
        row.unconfirmed = result.unconfirmed
        most = COPIES if result.unconfirmed else SEND_ATTEMPTS
        row.live = result.retry and row.attempts < most
        return False
    row.unconfirmed = False
    row.attempts = 0
    row.message_id = int(message.get("message_id") or 0)
    native = message.get("poll")
    row.tg_poll_id = str(native["id"]) if isinstance(native, dict) else None
    return True


# ---- answers ------------------------------------------------------------------------------


def _live(session: Session, row: PollMessage | None) -> Poll | None:
    """The poll of a message, while the module is on for its club."""
    if row is None or not ModuleAccess(session, row.club_id).is_enabled(MODULE):
        return None
    athlete = session.get(Athlete, row.athlete_id)
    if athlete is None or athlete.deleted_at is not None:
        return None
    return session.get(Poll, row.poll_id)


def _patiently(session: Session, write: Callable[[], object]) -> None:
    """``write`` and commit, again when the database was busy: an update is read once, and
    an answer lost here is lost for good."""
    for left in reversed(range(VOTE_ATTEMPTS)):
        try:
            write()
            session.commit()
            return
        except OperationalError:
            session.rollback()
            if not left:
                raise


def _row_of(session: Session, tg_poll_id: str, voter: str, now: datetime) -> PollMessage | None:
    """The message of a native poll. A poll that was sent while the connection broke is
    not known by its identifier: the first answer from that chat tells it, when only one
    such poll still takes answers there. Does not commit."""
    row = session.scalar(select(PollMessage).where(PollMessage.tg_poll_id == tg_poll_id))
    if row is not None or not tg_poll_id:
        return row
    lost = session.scalars(
        select(PollMessage)
        .join(Poll, Poll.id == PollMessage.poll_id)
        .where(
            PollMessage.chat_id == voter,
            PollMessage.unconfirmed.is_(True),
            PollMessage.tg_poll_id.is_(None),
            Poll.anonymous.is_(False),
            Poll.closes_at > now - LATE,
            Poll.closed_at.is_(None) | (Poll.closed_at >= Poll.closes_at),
        )
    ).all()
    if len(lost) != 1:
        return None
    lost[0].tg_poll_id, lost[0].unconfirmed = tg_poll_id, False
    return lost[0]


def _native(upd: TelegramUpdate, answer: dict[str, Any]) -> None:
    session = upd.session
    voter = str((answer.get("user") or {}).get("id"))
    chosen = answer.get("option_ids") or []

    def write() -> None:
        row = _row_of(session, str(answer.get("poll_id") or ""), voter, upd.now)
        poll = _live(session, row)
        if row is None or poll is None or voter != row.chat_id or not _person(session, poll, row):
            return
        if chosen:
            cast_vote(
                session,
                poll,
                row.athlete_id,
                chosen,
                PollChannel.TELEGRAM,
                source_id=row.id,
                now=upd.now,
                in_time=row.self_closing,
            )
        else:
            retract(session, poll, row.athlete_id, row.id, now=upd.now, in_time=row.self_closing)

    try:
        _patiently(session, write)
    except ValidationFailed:
        session.rollback()  # closed meanwhile: the answer does not count


def _pressed(upd: TelegramUpdate, query: dict[str, Any]) -> None:
    data = str(query.get("data") or "")
    if not data.startswith(CALLBACK):
        return
    upd.handled = True
    session = upd.session
    row_id, _, position = data.removeprefix(CALLBACK).partition(":")
    row = session.get(PollMessage, row_id)
    poll = _live(session, row)
    voter = query.get("from") or {}
    if row is None or poll is None or not poll.anonymous or str(voter.get("id")) != row.chat_id:
        return
    if row.message_id is None and isinstance(query.get("message"), dict):
        # The message has arrived after all, though Telegram never said so.
        row.message_id = int(query["message"].get("message_id") or 0) or None
        row.unconfirmed = row.message_id is None
        session.commit()
    said = "polls.telegram.voted"
    if _person(session, poll, row) is None:
        said = "polls.error.not_addressed"
    else:
        channel = PollChannel.TELEGRAM
        try:
            _patiently(
                session,
                lambda: cast_vote(session, poll, row.athlete_id, [position], channel, now=upd.now),
            )
        except ValidationFailed as exc:
            session.rollback()
            said = exc.errors["choices"]
    session.commit()  # nothing is held while Telegram is being called
    text = upd.t.gettext(said)
    upd.telegram.answer_callback(str(query.get("id") or ""), text)
    if row.message_id:
        shown = f"{poll.question}\n\n{text}"
        if upd.telegram.edit_plain(row.chat_id, row.message_id, shown).ok:
            row.live = False  # its buttons are gone: nothing to close later
            session.commit()


def handle(upd: TelegramUpdate) -> None:
    answer, query = upd.raw.get("poll_answer"), upd.raw.get("callback_query")
    if isinstance(answer, dict):
        _native(upd, answer)
    elif isinstance(query, dict):
        _pressed(upd, query)


HANDLER = UpdateHandler(MODULE, handle, update_types=("poll_answer", "callback_query"), order=60)


# ---- closing ------------------------------------------------------------------------------


def close_messages(session: Session, channel: TelegramChannel | None, closed_text: str) -> int:
    """Close in Telegram the messages of closed polls: ``stopPoll`` for a native poll that
    Telegram does not close by itself, the buttons taken away otherwise. ``channel`` None
    (a dry run, no token): nothing is called. Safe to repeat."""
    rows = session.execute(
        select(PollMessage, Poll)
        .join(Poll, Poll.id == PollMessage.poll_id)
        .where(PollMessage.live.is_(True), Poll.status == PollStatus.CLOSED.value)
        .order_by(PollMessage.attempts, PollMessage.id)
        .limit(CLOSE_BATCH)
    ).all()
    session.commit()
    failures = 0
    for row, poll in rows:
        if failures >= FAILURES_IN_A_ROW:
            break
        by_deadline = poll.closed_at is not None and aware(poll.closed_at) >= aware(poll.closes_at)
        done = channel is None or not row.message_id or (row.self_closing and by_deadline)
        if not done:
            assert channel is not None and row.message_id
            if row.tg_poll_id:
                result = channel.stop_poll(row.chat_id, row.message_id)
            else:
                text = f"{poll.question}\n\n{closed_text}"
                result = channel.edit_plain(row.chat_id, row.message_id, text)
            row.attempts += 1
            failures = failures + 1 if result.retry and not result.ok else 0
            done = result.ok or not result.retry or row.attempts >= CLOSE_ATTEMPTS
        row.live = not done
        session.commit()
    return len(rows)
