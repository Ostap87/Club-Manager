"""What the attendance module puts into the administrator's trash (``app/core/trash.py``)."""

from __future__ import annotations

from sqlalchemy.orm import Session

from app.core.purge import purge_kind
from app.core.trash import TrashKind, day, join
from app.modules.athletes.models import MemberClub
from app.modules.attendance.models import AttendanceSession
from app.modules.attendance.service import restore_session


def _session(session: Session, s: AttendanceSession) -> str:
    club = session.get(MemberClub, s.member_club_id)
    start = s.start_time.strftime("%H:%M") if s.start_time else ""
    return join(day(s.held_on), start, club.name if club is not None else "")


KINDS = [
    TrashKind(
        "attendance_session",
        AttendanceSession,
        "attendance.trash.session",
        _session,
        # No parent: an administrator sees the trainings of a deleted club in the history.
        restore=restore_session,
        # Its marks go with it.
        purge=purge_kind("attendance_mark"),
        purge_note=lambda _s, _ctx, _row, t: str(t.gettext("attendance.trash.session_note")),
        order=30,
    ),
]
