"""The cards of athletes who left long ago, for the page of personal data past its period
(``app.core.retention``)."""

from __future__ import annotations

from datetime import UTC, date, datetime, time

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.context import ClubContext
from app.core.rbac.service import PermissionService
from app.core.retention import RetentionKind, RetentionRow
from app.core.storage import current_storage
from app.modules.athletes.models import Athlete, AthleteStatus
from app.modules.athletes.service import AthleteService


def _left(session: Session, ctx: ClubContext, before: date) -> list[RetentionRow]:
    """Nobody writes down the day an athlete left, so the period counts from the last
    change of the card: never earlier than the day the status became "left"."""
    start = datetime.combine(before, time.min, tzinfo=ctx.local_now().tzinfo)
    athletes = session.scalars(
        select(Athlete)
        .where(
            Athlete.club_id == ctx.club_id,
            Athlete.deleted_at.is_(None),
            Athlete.status == AthleteStatus.LEFT.value,
            Athlete.updated_at < start.astimezone(UTC),
        )
        .order_by(Athlete.updated_at, Athlete.id)
    )
    return [RetentionRow(a.id, a.full_name, a.updated_at.date(), athlete_id=a.id) for a in athletes]


def _remove(session: Session, ctx: ClubContext, athlete_id: str) -> None:
    perms = PermissionService(session, ctx.actor)
    svc = AthleteService(session, ctx, perms, current_storage())
    svc.delete(svc.repo.get(athlete_id))


KINDS = [
    RetentionKind(
        "athlete",
        "athletes.retention.label",
        "athletes.retention.hint",
        36,
        _left,
        _remove,
        order=10,
    )
]
