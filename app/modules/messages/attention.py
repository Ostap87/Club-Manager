"""Threads of the cabinets on «Потребує уваги» (``app/core/attention.py``): an athlete or a
parent wrote and nobody has answered for longer than the club allows."""

from __future__ import annotations

from collections.abc import Iterator
from datetime import timedelta

from sqlalchemy import func, or_, select

from app.core.attention import DEFAULT_ACTION, AttentionItem, AttentionQuery, AttentionSource
from app.core.db import utcnow
from app.modules.athletes.models import Athlete
from app.modules.athletes.queries import scoped
from app.modules.messages.models import CabinetMessage
from app.modules.messages.service import MESSAGE, UNREAD_DAYS


def unanswered(q: AttentionQuery) -> Iterator[AttentionItem]:
    live = (CabinetMessage.club_id == q.ctx.club_id, CabinetMessage.deleted_at.is_(None))
    window = utcnow() - timedelta(days=UNREAD_DAYS)
    answers = (
        select(CabinetMessage.athlete_id, func.max(CabinetMessage.created_at).label("at"))
        .where(
            *live,
            CabinetMessage.from_staff.is_(True),
            # An older answer cannot be later than a message of the window.
            CabinetMessage.created_at >= window,
        )
        .group_by(CabinetMessage.athlete_id)
        .subquery()
    )
    # The wait starts with the first message after the last answer: somebody who writes
    # every day must not look like somebody who has just written.
    first, last = func.min(CabinetMessage.created_at), func.max(CabinetMessage.created_at)
    stmt = (
        select(Athlete.id, Athlete.last_name, Athlete.first_name, first, last)
        .join(CabinetMessage, CabinetMessage.athlete_id == Athlete.id)
        .outerjoin(answers, answers.c.athlete_id == Athlete.id)
        .where(
            *live,
            Athlete.deleted_at.is_(None),
            CabinetMessage.from_staff.is_(False),
            CabinetMessage.created_at >= window,
            or_(answers.c.at.is_(None), CabinetMessage.created_at > answers.c.at),
        )
        .group_by(Athlete.id, Athlete.last_name, Athlete.first_name)
        .having(first < q.unanswered_before)
        .order_by(first)
    )
    may_write = q.perms.can(f"{MESSAGE}.update")
    action = "messages.attention.answer" if may_write else DEFAULT_ACTION
    for athlete_id, last_name, first_name, since, latest in q.session.execute(scoped(stmt, q.ctx)):
        yield AttentionItem(
            key=athlete_id,
            occurrence="unanswered",
            moment=latest,  # one more message is another matter
            title=q.t.gettext("messages.attention.unanswered"),
            subject=f"{last_name} {first_name}",
            since=q.day(since),
            href=f"/messages/{athlete_id}",
            action_key=action,
        )


SOURCES = [
    AttentionSource(
        "messages.unanswered",
        "messages.attention.title",
        unanswered,
        icon="message",
        order=51,
        permissions=(MESSAGE,),
    )
]
