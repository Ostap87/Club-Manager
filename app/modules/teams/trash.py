"""What the teams module puts into the administrator's trash (``app/core/trash.py``)."""

from __future__ import annotations

from sqlalchemy.orm import Session

from app.core.models import User
from app.core.purge import purge_kind
from app.core.trash import TrashKind, day, join
from app.modules.athletes.models import Athlete
from app.modules.athletes.trash import athlete_name
from app.modules.teams.models import Team, TeamLeg, TeamMember, TeamStaff


def _team_name(session: Session, team_id: str) -> str:
    team = session.get(Team, team_id)
    return team.name if team is not None else ""


def _team(session: Session, t: Team) -> str:
    return join(t.name, day(t.starts_on), t.destination)


def _member(session: Session, m: TeamMember) -> str:
    return join(athlete_name(session, m.athlete_id), _team_name(session, m.team_id))


def _staff(session: Session, s: TeamStaff) -> str:
    user = session.get(User, s.user_id) if s.user_id else None
    name = user.display_name if user is not None else s.name
    return join(name, _team_name(session, s.team_id))


def _leg(session: Session, leg: TeamLeg) -> str:
    return join(leg.title, leg.place, _team_name(session, leg.team_id))


KINDS = [
    TrashKind(
        "team",
        Team,
        "teams.trash.team",
        _team,
        # Its members, staff and legs go with it.
        purge=purge_kind("team_member", "team_staff", "team_leg", "team_leg_person"),
        order=46,
    ),
    TrashKind(
        "team_member",
        TeamMember,
        "teams.trash.member",
        _member,
        parents=(("team_id", Team), ("athlete_id", Athlete)),
        purge=purge_kind("team_leg_person"),
        order=47,
    ),
    TrashKind(
        "team_staff",
        TeamStaff,
        "teams.trash.staff",
        _staff,
        parents=(("team_id", Team),),
        purge=purge_kind("team_leg_person"),
        order=48,
    ),
    TrashKind(
        "team_leg",
        TeamLeg,
        "teams.trash.leg",
        _leg,
        parents=(("team_id", Team),),
        purge=purge_kind("team_leg_person"),
        order=49,
    ),
]
