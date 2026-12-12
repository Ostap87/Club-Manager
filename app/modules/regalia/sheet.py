"""Rows for the printable athlete sheet: current belts/ranks and titles."""

from __future__ import annotations

from typing import Any

from sqlalchemy.orm import Session

from app.core.context import ClubContext
from app.modules.athletes.extensions import SheetRow, SheetSection
from app.modules.athletes.models import Athlete
from app.modules.regalia.service import REGALIA, award_service, current_ranks, title_service


def _d(value: Any) -> str:
    return value.strftime("%d.%m.%Y") if value else ""


def sheet_rows(
    session: Session, ctx: ClubContext, athlete: Athlete, t: Any, _tournament_id: str | None
) -> list[SheetRow]:
    rows: list[SheetRow] = []
    for cur in current_ranks(award_service(session, ctx).for_athlete(athlete)):
        award = cur.award
        parts = [cur.rank.name]
        if cur.is_belt and cur.stripes:
            parts.append(t.gettext("regalia.sheet.stripes", n=cur.stripes))
        parts.append(t.gettext("regalia.sheet.since", date=_d(cur.since)))
        if cur.stripe_since:
            parts.append(t.gettext("regalia.sheet.stripe_since", date=_d(cur.stripe_since)))
        if award.federation:
            parts.append(award.federation.short_name)
        if award.certificate_no:
            parts.append(f"№ {award.certificate_no}")
        label = award.discipline.name if award.discipline else t.gettext("regalia.sheet.rank")
        rows.append(SheetRow(label, " · ".join(parts)))
    for ttl in title_service(session, ctx).for_athlete(athlete):
        value = " · ".join(x for x in (ttl.name, ttl.issuer or "", _d(ttl.awarded_on)) if x)
        rows.append(SheetRow(t.gettext(f"regalia.kind.{ttl.kind}"), value, wide=True))
    return rows


SHEET = SheetSection("regalia", "regalia.section", REGALIA, sheet_rows, order=10)
