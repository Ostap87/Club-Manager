"""The personal cabinet: how the athlete has been coming (``picture``). The QR code for the
entrance is the button of the top bar (``athlete.entry_code``)."""

from __future__ import annotations

from datetime import date
from typing import Any

from sqlalchemy.orm import Session

from app.modules.athletes.extensions import PortalCard
from app.modules.athletes.models import Athlete
from app.modules.attendance.picture import ask, picture

MONTHS = 3  # of the default period
RECENT = 6


def card(session: Session, club_id: str, athlete: Athlete, today: date) -> dict[str, Any] | None:
    # Asked by club and athlete only; nobody's permissions are involved.
    found = picture(session, club_id, athlete.id, ask({}, today), None)
    if not found.ever and not found.days:  # not even a private training
        return None
    return {"picture": found, "base": f"/my/attendance?a={athlete.id}"}


def out(card: dict[str, Any]) -> dict[str, Any]:
    p = card["picture"]
    marked = [d for d in reversed(p.days.values()) if d.status]
    return {
        "months": MONTHS,
        "present": p.figures.attended,
        "total": p.figures.counted,
        "last_visit": p.last_visit and p.last_visit.isoformat(),
        "recent": [{"date": d.on.isoformat(), "status": d.status} for d in marked[:RECENT]],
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
