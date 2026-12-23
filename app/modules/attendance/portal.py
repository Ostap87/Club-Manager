"""The personal cabinet: how often the athlete trains. The QR code for the entrance is the
button of the top bar (``athlete.entry_code``)."""

from __future__ import annotations

from datetime import date
from typing import Any

from sqlalchemy.orm import Session

from app.core.context import SYSTEM, ClubContext
from app.core.rbac.service import PermissionService
from app.modules.athletes.extensions import PortalCard
from app.modules.athletes.models import Athlete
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


def out(card: dict[str, Any]) -> dict[str, Any]:
    stats = card["stats"]
    return {
        "months": card["months"],
        "present": stats.present,
        "total": stats.total,
        "last_visit": stats.last_visit and stats.last_visit.isoformat(),
        "recent": [{"date": day.isoformat(), "status": status} for day, status in card["recent"]],
    }


CARD = PortalCard(
    key="attendance",
    label_key="attendance.portal.title",
    template="attendance/_portal.html",
    context=card,
    icon="calendar",
    order=20,
    out=out,
)
