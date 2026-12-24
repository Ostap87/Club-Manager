"""What the competitions module puts into the administrator's trash (``app/core/trash.py``)."""

from __future__ import annotations

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.context import ClubContext
from app.core.purge import purge_kind
from app.core.trash import TrashError, TrashKind, day, join, restore_row
from app.modules.athletes.models import Athlete
from app.modules.athletes.trash import athlete_name
from app.modules.competitions.models import Registration, Result, Tournament
from app.modules.competitions.service import registration_service


def _tournament(session: Session, t: Tournament) -> str:
    return join(t.name, day(t.starts_on), t.location)


def _result(session: Session, r: Result) -> str:
    return join(athlete_name(session, r.athlete_id), r.event_name, day(r.event_date))


def _registration(session: Session, r: Registration) -> str:
    tournament = session.get(Tournament, r.tournament_id)
    return join(
        athlete_name(session, r.athlete_id), tournament.name if tournament is not None else ""
    )


def _restore_registration(session: Session, ctx: ClubContext, r: Registration) -> None:
    """One live registration of an athlete for a tournament and a discipline: the rule of
    ``RegistrationService.insert``, which the database does not keep by itself."""
    again = session.scalar(
        select(Registration.id).where(
            Registration.club_id == ctx.club_id,
            Registration.deleted_at.is_(None),
            Registration.athlete_id == r.athlete_id,
            Registration.tournament_id == r.tournament_id,
            Registration.discipline_id.is_(None)
            if r.discipline_id is None
            else Registration.discipline_id == r.discipline_id,
        )
    )
    if again is not None:
        raise TrashError("trash.error.conflict")
    restore_row(session, ctx, r)
    registration_service(session, ctx).answer_request(r)


KINDS = [
    TrashKind(
        "tournament",
        Tournament,
        "competitions.trash.tournament",
        _tournament,
        # Its registrations and the requests of the cabinets go with it; results,
        # policies and teams keep their place.
        purge=purge_kind("tournament_registration", "tournament_request"),
        purge_note=lambda _s, _ctx, _row, t: str(t.gettext("competitions.trash.tournament_note")),
        order=40,
    ),
    # A result outlives its tournament (the event's name and date are kept in the result),
    # so only the athlete is a parent.
    TrashKind(
        "competition_result",
        Result,
        "competitions.trash.result",
        _result,
        parents=(("athlete_id", Athlete),),
        purge=purge_kind(),
        order=42,
    ),
    TrashKind(
        "tournament_registration",
        Registration,
        "competitions.trash.registration",
        _registration,
        parents=(("athlete_id", Athlete), ("tournament_id", Tournament)),
        restore=_restore_registration,
        purge=purge_kind(),
        order=44,
    ),
]
