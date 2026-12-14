"""What the competitions module puts into the administrator's trash (``app/core/trash.py``)."""

from __future__ import annotations

from sqlalchemy.orm import Session

from app.core.trash import TrashKind, day, join
from app.modules.athletes.models import Athlete
from app.modules.athletes.trash import athlete_name
from app.modules.competitions.models import Registration, Result, Tournament


def _tournament(session: Session, t: Tournament) -> str:
    return join(t.name, day(t.starts_on), t.location)


def _result(session: Session, r: Result) -> str:
    return join(athlete_name(session, r.athlete_id), r.event_name, day(r.event_date))


def _registration(session: Session, r: Registration) -> str:
    tournament = session.get(Tournament, r.tournament_id)
    return join(
        athlete_name(session, r.athlete_id), tournament.name if tournament is not None else ""
    )


KINDS = [
    TrashKind("tournament", Tournament, "competitions.trash.tournament", _tournament, order=40),
    # A result outlives its tournament (the event's name and date are kept in the result),
    # so only the athlete is a parent.
    TrashKind(
        "competition_result",
        Result,
        "competitions.trash.result",
        _result,
        parents=(("athlete_id", Athlete),),
        order=42,
    ),
    TrashKind(
        "tournament_registration",
        Registration,
        "competitions.trash.registration",
        _registration,
        parents=(("athlete_id", Athlete), ("tournament_id", Tournament)),
        order=44,
    ),
]
