"""What the profiles module puts into the administrator's trash (``app/core/trash.py``)."""

from __future__ import annotations

from sqlalchemy.orm import Session

from app.core.models import User
from app.core.purge import purge_kind
from app.core.trash import TrashKind, day, join
from app.modules.athletes.models import MemberClub
from app.modules.profiles.models import CoachAssignment


def _assignment(session: Session, a: CoachAssignment) -> str:
    user = session.get(User, a.user_id)
    club = session.get(MemberClub, a.member_club_id)
    return join(
        user.display_name if user is not None else "",
        club.name if club is not None else "",
        day(a.since),
    )


KINDS = [
    TrashKind(
        "coach_assignment",
        CoachAssignment,
        "profiles.trash.assignment",
        _assignment,
        parents=(("member_club_id", MemberClub),),
        purge=purge_kind("coach_assignment_discipline"),
        order=20,
    ),
]
