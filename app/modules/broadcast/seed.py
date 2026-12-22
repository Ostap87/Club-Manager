"""Demo broadcasts: a draft and one that reached some and missed others. Nothing is put
into the queue, so nothing is ever sent from demo data."""

from __future__ import annotations

from datetime import timedelta

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.context import ClubContext
from app.core.db import utcnow
from app.modules.athletes.domain import age_on
from app.modules.athletes.models import Athlete, AthleteStatus
from app.modules.broadcast.models import (
    Broadcast,
    BroadcastRecipient,
    BroadcastStatus,
    RecipientStatus,
)
from app.modules.broadcast.people import CHANNELS, PARENT, SELF
from app.modules.portal.service import SELF_AGE

TEXT = "Добрий день!\n\nУ суботу об 11:00 запрошуємо спортсменів і батьків на збори в залі 1."


def seed(db: Session, ctx: ClubContext, count: int) -> None:
    if db.scalar(select(Broadcast.id).where(Broadcast.club_id == ctx.club_id).limit(1)):
        return
    athletes = db.scalars(
        select(Athlete)
        .where(
            Athlete.club_id == ctx.club_id,
            Athlete.deleted_at.is_(None),
            Athlete.status == AthleteStatus.ACTIVE.value,
        )
        .order_by(Athlete.sort_name)
        .limit(6)
    ).all()
    if not athletes:
        return
    now = utcnow()
    done = Broadcast(
        club_id=ctx.club_id,
        title="Клубні збори",
        text=TEXT,
        selection={"athletes": [a.id for a in athletes]},
        channels=list(CHANNELS),
        confirmed=[a.id for a in athletes],
        status=BroadcastStatus.DONE.value,
        started_at=now - timedelta(days=2),
        finished_at=now - timedelta(days=2) + timedelta(minutes=4),
    )
    draft = Broadcast(
        club_id=ctx.club_id,
        title="Зміна розкладу",
        text="Добрий день, {ім'я}!\n\nЗ {дата} група «{група}» тренується о 18:30.",
        selection={"athletes": [athletes[0].id]},
        channels=list(CHANNELS),
        confirmed=[],
    )
    db.add_all([done, draft])
    db.flush()
    fates = (
        (RecipientStatus.SENT, "telegram"),
        (RecipientStatus.SENT, "email"),
        (RecipientStatus.SENT, "in_app"),
        (RecipientStatus.FAILED, "email"),
        (RecipientStatus.NO_CHANNEL, None),
    )
    for n, a in enumerate(athletes):
        status, channel = fates[n % len(fates)]
        young = age_on(a.birth_date, ctx.today()) < SELF_AGE  # the parents are told
        db.add(
            BroadcastRecipient(
                club_id=ctx.club_id,
                broadcast_id=done.id,
                person_key=f"{'g' if young else 'a'}:{a.id}",
                relation=PARENT if young else SELF,
                athlete_ids=[a.id],
                channel=channel,
                status=status.value,
                sent_at=done.finished_at if status == RecipientStatus.SENT else None,
            )
        )
