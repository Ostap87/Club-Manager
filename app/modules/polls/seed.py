"""Demo polls: a confirmation of participation that is open and an anonymous one that is
closed. Nothing is put into a queue, so nothing is ever sent from demo data."""

from __future__ import annotations

from datetime import datetime, timedelta

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.clock import club_timezone
from app.core.context import ClubContext
from app.core.db import utcnow
from app.modules.athletes.models import Athlete, AthleteStatus
from app.modules.broadcast.models import (
    Broadcast,
    BroadcastRecipient,
    BroadcastStatus,
    RecipientStatus,
)
from app.modules.polls.domain import PollSpec
from app.modules.polls.models import Poll, PollChannel, PollKind, PollStatus
from app.modules.polls.service import address, create
from app.modules.polls.voting import cast_vote

ANSWERS = ("Беру участь", "Не беру участі", "Ще не визначився")


def _sent(db: Session, ctx: ClubContext, title: str, spec: PollSpec, at: datetime) -> Broadcast:
    b = Broadcast(
        club_id=ctx.club_id,
        title=title,
        text="Добрий день! Дайте, будь ласка, відповідь.",
        message_type="poll",
        payload=spec.payload(club_timezone(db, ctx.club_id)),
        channels=["in_app"],
        confirmed=[],
        status=BroadcastStatus.DONE.value,
        started_at=at,
        finished_at=at,
    )
    db.add(b)
    db.flush()
    return b


def seed(db: Session, ctx: ClubContext, count: int) -> None:
    if db.scalar(select(Poll.id).where(Poll.club_id == ctx.club_id).limit(1)):
        return
    athletes = list(
        db.scalars(
            select(Athlete.id)
            .where(
                Athlete.club_id == ctx.club_id,
                Athlete.deleted_at.is_(None),
                Athlete.status == AthleteStatus.ACTIVE.value,
            )
            .order_by(Athlete.sort_name)
            .limit(8)
        )
    )
    if not athletes:
        return
    now = utcnow().replace(second=0, microsecond=0)
    camp = PollSpec(
        kind=PollKind.GATHERING.value,
        question="Збір «Зимовий табір»: чи берете ви участь?",
        options=ANSWERS,
        multiple=False,
        anonymous=False,
        closes_at=now + timedelta(days=7),
        subject="Зимовий табір",
    )
    hall = PollSpec(
        kind=PollKind.CUSTOM.value,
        question="Чи подобається вам новий зал?",
        options=("Так", "Ні"),
        multiple=False,
        anonymous=True,
        closes_at=now - timedelta(days=1),
    )
    for title, spec, votes in (
        ("Зимовий табір", camp, (0, 0, 1, 2, 0)),
        ("Новий зал", hall, (0, 0, 1, 0)),
    ):
        sent = now - timedelta(days=4)
        b = _sent(db, ctx, title, spec, sent)
        for athlete_id in athletes:
            db.add(
                BroadcastRecipient(
                    club_id=ctx.club_id,
                    broadcast_id=b.id,
                    person_key=f"a:{athlete_id}",
                    relation="self",
                    athlete_ids=[athlete_id],
                    channel="in_app",
                    status=RecipientStatus.SENT.value,
                    sent_at=sent,
                )
            )
        poll = create(db, ctx.club_id, spec, b.id)
        address(db, poll, athletes)
        for athlete_id, choice in zip(athletes, votes, strict=False):
            cast_vote(db, poll, athlete_id, [choice], PollChannel.CABINET, now=sent)
        if spec.closes_at <= now:
            poll.status, poll.closed_at = PollStatus.CLOSED.value, spec.closes_at
