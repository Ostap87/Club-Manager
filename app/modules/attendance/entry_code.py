"""What the personal cabinet asks attendance about the code for the entrance
(``athlete.entry_code``): the code drawn, and what the last scan of it came to."""

from __future__ import annotations

from collections.abc import Sequence
from datetime import UTC
from typing import Any

from markupsafe import Markup
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.i18n import Translator
from app.modules.athletes.extensions import EntryCode
from app.modules.athletes.models import Athlete, AthleteStatus
from app.modules.attendance import qr
from app.modules.attendance.models import AttendanceCode
from app.modules.attendance.qr_routes import answer


def code(session: Session, club_id: str, athlete: Athlete, make: bool) -> dict[str, Any] | None:
    """The athlete's own code, whether or not an entrance device is switched on right now:
    the club may scan with a device added later. An athlete who left the club («Вибув»)
    has none, and none is made for one; a pause keeps it."""
    if athlete.status == AthleteStatus.LEFT.value:
        return None
    if make:
        token = qr.ensure_code(session, club_id, athlete.id)
    else:
        row = qr.code_of(session, club_id, athlete.id)
        if row is None:
            return None
        token = row.token
    # Drawn by segno from the digits of the code: nothing a person typed is in it.
    return {"code": token, "svg": Markup(qr.qr_svg(token))}  # noqa: S704


def scans(
    session: Session, club_id: str, athlete_ids: Sequence[str], t: Translator
) -> dict[str, dict[str, Any]]:
    """The last scan of each athlete's code, worded as on the entrance device."""
    found: dict[str, dict[str, Any]] = {}
    for row in session.scalars(
        select(AttendanceCode).where(
            AttendanceCode.club_id == club_id,
            AttendanceCode.athlete_id.in_(athlete_ids),
            AttendanceCode.deleted_at.is_(None),
            AttendanceCode.last_scan_at.is_not(None),
        )
    ):
        outcome = qr.last_outcome(row)
        at = row.last_scan_at
        if outcome is None or at is None:
            continue
        told = answer(t, outcome)
        del told["name"]  # the cabinet knows whose code it is
        found[row.athlete_id] = {**told, "at": at if at.tzinfo else at.replace(tzinfo=UTC)}
    return found


ENTRY = EntryCode(code=code, scans=scans)
