"""What the athletes module puts into the administrator's trash (``app/core/trash.py``),
and the athlete's name for the records of other modules that belong to an athlete."""

from __future__ import annotations

from sqlalchemy.orm import Session

from app.core.context import ClubContext
from app.core.events.bus import bus
from app.core.tenancy import TenantRepository
from app.core.trash import TrashKind, day, join
from app.modules.athletes.models import Athlete, MemberClub
from app.modules.athletes.service import AthleteRestored


def athlete_name(session: Session, athlete_id: str | None) -> str:
    """Full name of an athlete, deleted or not."""
    athlete = session.get(Athlete, athlete_id) if athlete_id else None
    return athlete.full_name if athlete is not None else ""


def _athlete(session: Session, a: Athlete) -> str:
    return join(a.full_name, day(a.birth_date))


def _restore_athlete(session: Session, ctx: ClubContext, a: Athlete) -> None:
    """The same as ``AthleteService.restore``: other modules listen to the event."""
    repo: TenantRepository[Athlete] = TenantRepository(session, ctx)
    repo.model = Athlete
    repo.restore(a)
    bus.publish(
        session, AthleteRestored(club_id=ctx.club_id, actor_id=ctx.actor.user_id, athlete_id=a.id)
    )


def _club(session: Session, c: MemberClub) -> str:
    return join(c.name, c.city)


KINDS = [
    TrashKind(
        "athlete", Athlete, "athletes.trash.athlete", _athlete, restore=_restore_athlete, order=10
    ),
    TrashKind("member_club", MemberClub, "athletes.trash.member_club", _club, order=15),
]
