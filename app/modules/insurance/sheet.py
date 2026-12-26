"""Rows for the printable athlete sheet: the insurance that matters for printing.

Printed for a tournament: the policy covering that tournament (or a warning).
Otherwise: the athlete's current general policy.
"""

from __future__ import annotations

from typing import Any

from sqlalchemy.orm import Session

from app.core.context import ClubContext
from app.modules.athletes.extensions import SheetRow, SheetSection
from app.modules.athletes.models import Athlete
from app.modules.competitions.models import Tournament
from app.modules.competitions.service import TournamentRepository
from app.modules.insurance.models import InsurancePolicy
from app.modules.insurance.service import (
    INSURANCE,
    WARNING_DATES,
    WARNING_MISSING,
    InsuranceStatus,
    athlete_status,
    compared,
    counts_at,
    dates_conflict,
    insurance_service,
)


def _policy(p: InsurancePolicy) -> str:
    period = p.valid_until.strftime("%d.%m.%Y")
    if p.valid_from:
        period = f"{p.valid_from.strftime('%d.%m.%Y')} \u2013 {period}"
    return " · ".join(
        x for x in (p.provider, f"№ {p.policy_number}" if p.policy_number else "", period) if x
    )


def sheet_rows(
    session: Session, ctx: ClubContext, athlete: Athlete, t: Any, tournament_id: str | None
) -> list[SheetRow]:
    policies = insurance_service(session, ctx).for_athlete(athlete)
    if tournament_id:
        repo = TournamentRepository(session, ctx)
        found = repo.list(repo.query().where(Tournament.id == tournament_id))
        if found:
            tour = found[0]
            covering = [p for p in policies if counts_at(p, tour)]
            label = t.gettext("insurance.sheet.for_tournament")
            if not covering:
                doubtful = [p for p in policies if dates_conflict(p, tour)]
                if not doubtful:
                    return [SheetRow(label, t.gettext(WARNING_MISSING), wide=True)]
                p = max(doubtful, key=lambda p: p.valid_until)
                key, dates = compared(p, tour)
                said = (t.gettext(WARNING_DATES), p.provider, t.gettext(key, **dates))
                return [SheetRow(label, " · ".join(said), wide=True)]
            best = max(covering, key=lambda p: (p.tournament_id == tour.id, p.valid_until))
            return [SheetRow(label, _policy(best), wide=True)]
    status, policy = athlete_status(policies, ctx.today())
    label = t.gettext(f"insurance.status.{status.value}")
    if policy is None or status == InsuranceStatus.NONE:
        return [SheetRow(t.gettext("insurance.sheet.policy"), label, wide=True)]
    return [
        SheetRow(t.gettext("insurance.sheet.policy"), f"{label} · {_policy(policy)}", wide=True)
    ]


SHEET = SheetSection("insurance", "insurance.section", INSURANCE, sheet_rows, order=30)
