"""Polls from the side of the club: made when their broadcast goes out, read and closed by
those who may read and send that broadcast."""

from __future__ import annotations

import logging
from collections.abc import Iterable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.context import ClubContext
from app.core.db import read_once, utcnow
from app.core.errors import ValidationFailed
from app.core.jobs import partly_failed
from app.core.rbac.service import PermissionService
from app.core.tenancy import NotFound, TenantRepository
from app.modules.athletes.models import Athlete
from app.modules.broadcast.models import Broadcast, BroadcastRecipient
from app.modules.broadcast.service import BroadcastService
from app.modules.polls.domain import PollSpec
from app.modules.polls.models import (
    Poll,
    PollAnswer,
    PollChannel,
    PollRecipient,
    PollStatus,
    PollTally,
)
from app.modules.polls.results import NOT_FOR_YOU, Results, results_of
from app.modules.polls.voting import VOTERS, is_open

log = logging.getLogger("scm.polls")

CLOSED_SHOWN = 20  # closed polls the cabinet still lists


# ---- making ---------------------------------------------------------------------------------


def of_broadcast(session: Session, club_id: str, broadcast_id: str) -> Poll | None:
    return session.scalar(
        select(Poll).where(
            Poll.club_id == club_id,
            Poll.broadcast_id == broadcast_id,
            Poll.deleted_at.is_(None),
        )
    )


def create(session: Session, club_id: str, spec: PollSpec, broadcast_id: str) -> Poll:
    poll = Poll(
        club_id=club_id,
        broadcast_id=broadcast_id,
        kind=spec.kind,
        subject=spec.subject,
        subject_on=spec.subject_on,
        question=spec.question,
        options=list(spec.options),
        multiple=spec.multiple,
        anonymous=spec.anonymous,
        closes_at=spec.closes_at,
    )
    session.add(poll)
    session.flush()
    if spec.anonymous:
        for channel in PollChannel:
            for position in (VOTERS, *range(len(spec.options))):
                session.add(
                    PollTally(
                        club_id=club_id,
                        poll_id=poll.id,
                        channel=channel.value,
                        position=position,
                    )
                )
    return poll


def address(session: Session, poll: Poll, athlete_ids: Iterable[str]) -> None:
    """Add the athletes the poll is not addressed to yet. A broadcast remembers also those
    who were deleted for good since: there is nobody to address then."""
    known = set(
        session.scalars(select(PollRecipient.athlete_id).where(PollRecipient.poll_id == poll.id))
    )
    new = set(athlete_ids) - known
    if new:
        new &= set(session.scalars(select(Athlete.id).where(Athlete.club_id == poll.club_id)))
    for athlete_id in sorted(new):
        session.add(PollRecipient(club_id=poll.club_id, poll_id=poll.id, athlete_id=athlete_id))
    session.flush()


def start(session: Session, b: Broadcast, athlete_ids: Iterable[str]) -> Poll:
    """The poll of a broadcast that is going out, addressed to these athletes too. Raises
    ``ValidationFailed`` when the deadline has passed before anybody could answer: a draft
    may wait for days. Does not commit."""
    poll = of_broadcast(session, b.club_id, b.id)
    if poll is None:
        spec = PollSpec.from_payload(b.payload)
        if spec.closes_at <= utcnow():
            raise ValidationFailed({"closes_at": "polls.error.closes_passed"})
        poll = create(session, b.club_id, spec, b.id)
    address(session, poll, athlete_ids)
    return poll


@contextmanager
def apart(session: Session, poll_id: str) -> Iterator[None]:
    """A step of the job for one poll, committed: a broken poll must not stop the others."""
    try:
        yield
        session.commit()
    except Exception as e:
        session.rollback()
        log.error("Poll %s: a step of the job failed: %s", poll_id, type(e).__name__)
        partly_failed(e)


def address_all(session: Session) -> None:
    """Every athlete of the broadcast is addressed, also one whom no message could reach:
    the list of those who have not answered names them. Commits."""
    for poll_id, club_id, broadcast_id in session.execute(
        select(Poll.id, Poll.club_id, Poll.broadcast_id).where(
            Poll.status == PollStatus.OPEN.value, Poll.deleted_at.is_(None)
        )
    ).all():
        with apart(session, poll_id):
            told = session.scalars(
                select(BroadcastRecipient.athlete_ids).where(
                    BroadcastRecipient.club_id == club_id,
                    BroadcastRecipient.broadcast_id == broadcast_id,
                )
            )
            poll = session.get_one(Poll, poll_id)
            address(session, poll, {athlete_id for ids in told for athlete_id in ids})


def close_due(session: Session, now: datetime) -> int:
    """Close the polls whose deadline has come (their answers are refused since that
    moment anyway) or whose broadcast was deleted. Commits."""
    ids = session.scalars(
        select(Poll.id)
        .outerjoin(Broadcast, Broadcast.id == Poll.broadcast_id)
        .where(
            Poll.status == PollStatus.OPEN.value,
            (Poll.closes_at <= now) | Broadcast.id.is_(None) | Broadcast.deleted_at.is_not(None),
        )
    ).all()
    for poll_id in ids:
        with apart(session, poll_id):
            _close(session.get_one(Poll, poll_id), now)
    return len(ids)


def _close(poll: Poll, now: datetime) -> None:
    poll.status = PollStatus.CLOSED.value
    poll.closed_at = now


# ---- the staff ------------------------------------------------------------------------------


class _Repo(TenantRepository[Poll]):
    model = Poll


class PollService:
    """The rights are those of the broadcast that carries the poll."""

    def __init__(self, session: Session, ctx: ClubContext, perms: PermissionService) -> None:
        self.session = session
        self.repo = _Repo(session, ctx)
        self.broadcasts = BroadcastService(session, ctx, perms)

    def get(self, poll_id: str) -> tuple[Poll, Broadcast]:
        poll = self.repo.get(poll_id)
        if poll.broadcast_id is None:
            raise NotFound(f"Poll {poll_id}")
        return poll, self.broadcasts.get(poll.broadcast_id)

    def by_broadcast(self, broadcast_id: str) -> Poll:
        b = self.broadcasts.get(broadcast_id)
        poll = of_broadcast(self.session, b.club_id, b.id)
        if poll is None:
            raise NotFound(f"Poll of broadcast {broadcast_id}")
        return poll

    def results(self, poll: Poll, b: Broadcast) -> Results:
        """Names only of the athletes the person sees today; nothing at all, not even how
        many, when the recipients of the broadcast (debtors) are not the person's to know."""
        if not self.broadcasts.may_see_people(b):
            return NOT_FOR_YOU
        return results_of(self.session, poll, lambda ids: set(self.broadcasts.sources.seen(ids)))

    def can_close(self, poll: Poll) -> bool:
        return is_open(poll) and self.broadcasts.can_send()

    def close(self, poll: Poll) -> None:
        """Before the deadline, by hand. The messages in Telegram are closed by the job.
        Does not commit."""
        if poll.status == PollStatus.OPEN.value:
            _close(poll, utcnow())
            self.session.flush()


# ---- the cabinet ----------------------------------------------------------------------------


@dataclass(frozen=True)
class MyPoll:
    poll: Poll
    open: bool
    answered: bool
    choices: tuple[int, ...]  # always empty for an anonymous poll: nobody knows them

    @property
    def can_answer(self) -> bool:
        return self.open and not (self.poll.anonymous and self.answered)


def polls_of(session: Session, club_id: str, athlete_id: str) -> list[MyPoll]:
    """The polls addressed to the athlete: the open ones, the nearest deadline first, then
    the latest closed ones. The caller has checked whose cabinet it is."""
    key = ("polls.of", club_id, athlete_id)
    return list(read_once(session, key, lambda: _polls_of(session, club_id, athlete_id)))


def _polls_of(session: Session, club_id: str, athlete_id: str) -> list[MyPoll]:
    now = utcnow()
    found = [
        MyPoll(
            poll,
            is_open(poll, now),
            answered or bool(choices),
            () if poll.anonymous else tuple(choices or ()),
        )
        for poll, answered, choices in session.execute(
            select(Poll, PollRecipient.answered, PollAnswer.choices)
            .join(PollRecipient, PollRecipient.poll_id == Poll.id)
            .outerjoin(
                PollAnswer,
                (PollAnswer.poll_id == Poll.id)
                & (PollAnswer.athlete_id == PollRecipient.athlete_id)
                & PollAnswer.deleted_at.is_(None),
            )
            .where(
                Poll.club_id == club_id,
                Poll.deleted_at.is_(None),
                PollRecipient.club_id == club_id,
                PollRecipient.athlete_id == athlete_id,
            )
            .order_by(Poll.closes_at, Poll.id)
        )
    ]
    closed = [p for p in found if not p.open]
    return [p for p in found if p.open] + closed[::-1][:CLOSED_SHOWN]


def waiting_for(polls: Iterable[MyPoll]) -> list[MyPoll]:
    return [p for p in polls if p.open and not p.answered]
