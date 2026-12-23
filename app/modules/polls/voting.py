"""The one place an answer is written: from the cabinet and from Telegram alike.

One answer per athlete. In a named poll the last answer counts, whichever channel it came
from. In an anonymous poll the vote is counted once and cannot be changed (see
``models``). The deadline is checked here, by the stored moment, so a poll is closed at its
deadline whether or not the closing job has run.
"""

from __future__ import annotations

from collections.abc import Sequence
from datetime import UTC, datetime, timedelta

from sqlalchemy import select, update
from sqlalchemy.orm import Session

from app.core.db import savepoint, utcnow
from app.core.errors import ValidationFailed
from app.modules.polls.domain import clean_choices
from app.modules.polls.models import (
    Poll,
    PollAnswer,
    PollChannel,
    PollRecipient,
    PollStatus,
    PollTally,
)

VOTERS = -1  # ``PollTally.position`` of the number of people
LATE = timedelta(hours=25)


def aware(moment: datetime) -> datetime:
    return moment if moment.tzinfo else moment.replace(tzinfo=UTC)


def is_open(poll: Poll, now: datetime | None = None) -> bool:
    return (
        poll.status == PollStatus.OPEN.value
        and poll.deleted_at is None
        and (now or utcnow()) < aware(poll.closes_at)
    )


def _accepts(poll: Poll, now: datetime | None, in_time: bool) -> bool:
    """``in_time``: Telegram, which closed its poll at the deadline by itself, says that
    the answer was given before it; so it counts also when it is read later, unless the
    poll was closed by hand. Telegram keeps an unread answer for a day."""
    if is_open(poll, now):
        return True
    closes = aware(poll.closes_at)
    return (
        in_time
        and poll.deleted_at is None
        and closes <= (now or utcnow()) < closes + LATE
        and (poll.closed_at is None or aware(poll.closed_at) >= closes)
    )


def _locked(session: Session, poll_id: str) -> Poll:
    """The poll as it is now, held until the end of the transaction: answers and the
    closing of one poll go one after another (SQLite: the savepoint has the write lock)."""
    poll = session.scalar(
        select(Poll)
        .where(Poll.id == poll_id)
        .with_for_update()
        .execution_options(populate_existing=True)
    )
    if poll is None:
        raise ValidationFailed({"choices": "polls.error.closed"})
    return poll


def cast_vote(
    session: Session,
    poll: Poll,
    athlete_id: str,
    raw_choices: Sequence[int | str],
    channel: PollChannel,
    *,
    source_id: str | None = None,
    now: datetime | None = None,
    in_time: bool = False,
) -> None:
    """Record the athlete's answer. Raises ``ValidationFailed`` when the poll is closed,
    is not addressed to the athlete, the choice does not fit, or an anonymous vote is
    used already. ``in_time``: see :func:`_accepts`. Does not commit."""
    with savepoint(session):
        poll = _locked(session, poll.id)
        if not _accepts(poll, now, in_time):
            raise ValidationFailed({"choices": "polls.error.closed"})
        recipient = session.scalar(
            select(PollRecipient.id).where(
                PollRecipient.club_id == poll.club_id,
                PollRecipient.poll_id == poll.id,
                PollRecipient.athlete_id == athlete_id,
            )
        )
        if recipient is None:
            raise ValidationFailed({"choices": "polls.error.not_addressed"})
        choices = clean_choices(raw_choices, count=len(poll.options), multiple=poll.multiple)
        if poll.anonymous:
            _count(session, poll, recipient, choices, channel)
        else:
            _write(session, poll, athlete_id, choices, channel, source_id)


def _count(
    session: Session, poll: Poll, recipient_id: str, choices: list[int], channel: PollChannel
) -> None:
    taken = session.execute(
        update(PollRecipient)
        .where(PollRecipient.id == recipient_id, PollRecipient.answered.is_(False))
        .values(answered=True)
        .execution_options(synchronize_session=False)
    ).rowcount  # type: ignore[attr-defined]
    if not taken:
        raise ValidationFailed({"choices": "polls.error.voted"})
    session.execute(
        update(PollTally)
        .where(
            PollTally.poll_id == poll.id,
            PollTally.channel == channel.value,
            PollTally.position.in_([VOTERS, *choices]),
        )
        .values(votes=PollTally.votes + 1)
        .execution_options(synchronize_session=False)
    )


def _answer(session: Session, poll: Poll, athlete_id: str) -> PollAnswer | None:
    return session.scalar(
        select(PollAnswer)
        .where(PollAnswer.poll_id == poll.id, PollAnswer.athlete_id == athlete_id)
        .execution_options(populate_existing=True)
    )


def _write(
    session: Session,
    poll: Poll,
    athlete_id: str,
    choices: list[int],
    channel: PollChannel,
    source_id: str | None,
) -> None:
    answer = _answer(session, poll, athlete_id)
    if answer is None:
        answer = PollAnswer(club_id=poll.club_id, poll_id=poll.id, athlete_id=athlete_id)
        session.add(answer)
    answer.choices = choices
    answer.channel = channel.value
    answer.source_id = source_id
    session.flush()


def retract(
    session: Session,
    poll: Poll,
    athlete_id: str,
    source_id: str,
    *,
    now: datetime | None = None,
    in_time: bool = False,
) -> bool:
    """The vote was taken back in the Telegram message ``source_id``. It empties the
    athlete's answer only if that answer came from the same message: one given later in the
    cabinet, or in the other parent's chat, stays. Does not commit."""
    with savepoint(session):
        poll = _locked(session, poll.id)
        if poll.anonymous or not _accepts(poll, now, in_time):
            return False
        answer = _answer(session, poll, athlete_id)
        if answer is None or answer.source_id != source_id:
            return False
        answer.choices = []
        session.flush()
    return True
