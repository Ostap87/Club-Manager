"""Rows for the printable athlete sheet: the current medical certificate.

Printed for a tournament, the certificate is also checked against the tournament's
last day, because a certificate that expires before the event is not valid there.
"""

from __future__ import annotations

from datetime import date
from typing import Any

from sqlalchemy.orm import Session

from app.core.context import ClubContext
from app.core.rbac.service import PermissionService
from app.modules.athletes.extensions import SheetRow, SheetSection
from app.modules.athletes.models import Athlete
from app.modules.medical import domain
from app.modules.medical.service import MEDICAL, MedicalService


def _last_day(session: Session, ctx: ClubContext, tournament_id: str | None) -> date | None:
    if not tournament_id:
        return None
    try:
        from app.modules.competitions.models import Tournament
        from app.modules.competitions.service import TournamentRepository
    except ImportError:  # competitions module not installed
        return None
    repo = TournamentRepository(session, ctx)
    found = repo.list(repo.query().where(Tournament.id == tournament_id))
    return found[0].last_day if found else None


def sheet_rows(
    session: Session, ctx: ClubContext, athlete: Athlete, t: Any, tournament_id: str | None
) -> list[SheetRow]:
    history = MedicalService(session, ctx, PermissionService(session, ctx.actor)).history(
        athlete.id
    )
    cert = domain.current_by_athlete(history).get(athlete.id)
    label = t.gettext("medical.profile.title")
    status = domain.status(cert, date.today())
    if cert is None:
        return [SheetRow(label, t.gettext(f"medical.status.{status.value}"), wide=True)]
    parts = [
        t.gettext(f"medical.status.{status.value}"),
        t.gettext("medical.sheet.until", date=cert.valid_until.strftime("%d.%m.%Y")),
    ]
    if cert.issuer:
        parts.append(cert.issuer)
    rows = [SheetRow(label, " \u00b7 ".join(parts), wide=True)]
    last_day = _last_day(session, ctx, tournament_id)
    if last_day is not None and cert.valid_until < last_day:
        rows.append(
            SheetRow(t.gettext("medical.sheet.warning"), t.gettext("medical.sheet.expires_before"))
        )
    return rows


SHEET = SheetSection("medical", "medical.profile.title", MEDICAL, sheet_rows, order=25)
