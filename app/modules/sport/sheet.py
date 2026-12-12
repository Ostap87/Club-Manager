"""Rows for the printable athlete sheet: federation memberships and annual fees."""

from __future__ import annotations

from datetime import date
from typing import Any

from sqlalchemy.orm import Session

from app.core.context import ClubContext
from app.modules.athletes.extensions import SheetRow, SheetSection
from app.modules.athletes.models import Athlete
from app.modules.sport.service import MEMBERSHIP, fee_state, membership_service


def sheet_rows(
    session: Session, ctx: ClubContext, athlete: Athlete, t: Any, _tournament_id: str | None
) -> list[SheetRow]:
    today = date.today()
    latest: dict[str, Any] = {}
    for m in membership_service(session, ctx).for_athlete(athlete):
        cur = latest.get(m.federation_id)
        if cur is None or m.season > cur.season:
            latest[m.federation_id] = m
    rows = []
    for m in sorted(latest.values(), key=lambda m: m.federation.short_name):
        state = fee_state(m, today)
        parts = [t.gettext("sport.sheet.season", season=m.season)]
        if m.member_number:
            parts.append(f"№ {m.member_number}")
        fee = t.gettext(f"sport.fee.{state}")
        if state == "paid" and m.fee_paid_on:
            fee = f"{fee} {m.fee_paid_on.strftime('%d.%m.%Y')}"
        parts.append(fee)
        rows.append(SheetRow(m.federation.short_name, " · ".join(parts)))
    return rows


SHEET = SheetSection("federations", "sport.section", MEMBERSHIP, sheet_rows, order=20)
