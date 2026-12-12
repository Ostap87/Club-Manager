"""Rows for the printable athlete sheet: tournament entry and the competition record."""

from __future__ import annotations

from typing import Any

from sqlalchemy.orm import Session

from app.core.context import ClubContext
from app.modules.athletes.domain import age_on
from app.modules.athletes.extensions import SheetRow, SheetSection
from app.modules.athletes.models import Athlete
from app.modules.competitions.service import (
    RESULTS,
    registration_service,
    result_service,
    summarize,
)


def _d(value: Any) -> str:
    return value.strftime("%d.%m.%Y") if value else ""


def sheet_rows(
    session: Session, ctx: ClubContext, athlete: Athlete, t: Any, tournament_id: str | None
) -> list[SheetRow]:
    rows: list[SheetRow] = []
    if tournament_id:
        regs = [
            r
            for r in registration_service(session, ctx).for_athlete(athlete)
            if r.tournament_id == tournament_id
        ]
        if regs:
            reg = regs[0]
            tour = reg.tournament
            when = _d(tour.starts_on)
            if tour.ends_on and tour.ends_on != tour.starts_on:
                when = f"{when} \u2013 {_d(tour.ends_on)}"
            place = " · ".join(x for x in (tour.name, when, tour.location or "") if x)
            rows.append(SheetRow(t.gettext("competitions.sheet.tournament"), place, wide=True))
            rows.append(
                SheetRow(
                    t.gettext("competitions.field.discipline"),
                    reg.discipline.name if reg.discipline else "",
                )
            )
            rows.append(
                SheetRow(
                    t.gettext("competitions.sheet.age_at_event"),
                    t.gettext("athletes.sheet.age", age=age_on(athlete.birth_date, tour.starts_on)),
                )
            )
            rows.append(
                SheetRow(t.gettext("competitions.field.weight_class"), reg.weight_class or "")
            )
            rows.append(
                SheetRow(t.gettext("competitions.field.age_category"), reg.age_category or "")
            )
            rows.append(
                SheetRow(
                    t.gettext("competitions.field.status"),
                    t.gettext(f"competitions.status.{reg.status}"),
                )
            )
    s = summarize(result_service(session, ctx).for_athlete(athlete))
    if s.events:
        rows.append(
            SheetRow(
                t.gettext("competitions.sheet.record"),
                t.gettext(
                    "competitions.sheet.record_value",
                    events=s.events,
                    gold=s.gold,
                    silver=s.silver,
                    bronze=s.bronze,
                    wins=s.wins,
                    losses=s.losses,
                ),
                wide=True,
            )
        )
    return rows


SHEET = SheetSection("competitions", "competitions.section", RESULTS, sheet_rows, order=40)
