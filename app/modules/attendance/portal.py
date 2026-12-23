"""The personal cabinet: how often the athlete trains, and the athlete's QR code for
the entrance device."""

from __future__ import annotations

from datetime import date
from typing import Any

from sqlalchemy.orm import Session

from app.core.context import SYSTEM, ClubContext
from app.core.rbac.service import PermissionService
from app.modules.athletes.extensions import PortalCard
from app.modules.athletes.models import Athlete
from app.modules.attendance import entry_code
from app.modules.attendance.service import AttendanceService

MONTHS = 3
RECENT = 6


def card(session: Session, club_id: str, athlete: Athlete, today: date) -> dict[str, Any] | None:
    # Both readers ask by club and athlete only; nobody's permissions are involved.
    svc = AttendanceService(
        session, ClubContext(club_id=club_id, actor=SYSTEM), PermissionService(session, SYSTEM)
    )
    stats = svc.athlete_stats(athlete.id, today, MONTHS)
    recent = svc.recent_sessions(athlete.id, RECENT)
    if not recent:
        return None
    return {"stats": stats, "recent": recent, "months": MONTHS}


CARD = PortalCard(
    key="attendance",
    label_key="attendance.portal.title",
    template="attendance/_portal.html",
    context=card,
    icon="calendar",
    order=20,
)


def code_card(
    session: Session, club_id: str, athlete: Athlete, today: date
) -> dict[str, Any] | None:
    """The button that opens the athlete's own QR code (the dialog of the top bar, see
    ``app/modules/portal/entry_code.py``). It is there
    whenever the attendance module is on for the cabinet (the portal asks only enabled
    modules), whether or not an entrance device is switched on right now: the club may
    scan with a device added later, or read the code from the screen. The first view
    makes the code, as the printable card does. An athlete who left the club («Вибув»)
    has no card at all (nothing is made for one); a pause keeps it."""
    return entry_code.code(session, club_id, athlete, True)


CODE_CARD = PortalCard(
    key="attendance_code",
    label_key="attendance.code.portal.title",
    template="attendance/_portal_code.html",
    context=code_card,
    icon="id-badge",
    order=15,
)
