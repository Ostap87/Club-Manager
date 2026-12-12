"""Columns and a filter that membership adds to the athletes report dataset."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from datetime import date
from typing import Any

from sqlalchemy import Select, select
from sqlalchemy.orm import Session

from app.core.context import ClubContext
from app.core.i18n import Translator
from app.core.reports import DatasetExtension, ReportColumn, ReportFilter, RunContext
from app.modules.athletes.models import Athlete
from app.modules.membership import domain
from app.modules.membership.models import Membership
from app.modules.membership.service import MEMBERSHIP, PAYMENT, current_by_athlete

GROUP = "membership.report.group"
STATES = ("debtors", "expired", "expiring", "active", "frozen", "none")


def _current(session: Session, club_id: str) -> dict[str, Membership]:
    rows = session.scalars(
        select(Membership).where(Membership.club_id == club_id, Membership.deleted_at.is_(None))
    ).all()
    return current_by_athlete(rows)


def _options(_s: Session, _c: ClubContext, t: Translator) -> list[tuple[str, str]]:
    return [(s, t.gettext(f"membership.report.state.{s}")) for s in STATES]


def _filter(stmt: Select[Any], value: Any, rc: RunContext) -> Select[Any]:
    current = _current(rc.session, rc.ctx.club_id)
    if value == "none":
        return stmt.where(Athlete.id.not_in(list(current)))
    if value == "debtors":
        ids = [a for a, m in current.items() if domain.debt(m) > 0]
    elif value in ("expired", "expiring", "active", "frozen"):
        ids = [a for a, m in current.items() if domain.status(m, rc.today) == value]
    else:
        return stmt
    return stmt.where(Athlete.id.in_(ids))


def _prepare(session: Session, ctx: ClubContext, rows: Sequence[Any]) -> Mapping[str, Any]:
    return {"membership": _current(session, ctx.club_id) if rows else {}}


def _m(a: Athlete, rc: RunContext) -> Membership | None:
    m: Membership | None = rc.data.get("membership", {}).get(a.id)
    return m


def _status(a: Athlete, rc: RunContext) -> str | None:
    m = _m(a, rc)
    return rc.t.gettext(f"membership.status.{domain.status(m, rc.today)}") if m else None


def _until(a: Athlete, rc: RunContext) -> date | None:
    m = _m(a, rc)
    return m.end_date if m else None


def _debt(a: Athlete, rc: RunContext) -> Any:
    m = _m(a, rc)
    return domain.debt(m) if m else None


EXTENSION = DatasetExtension(
    dataset="athletes",
    filters=[
        ReportFilter(
            "membership_state",
            "membership.report.state",
            "choice",
            MEMBERSHIP,
            _filter,
            _options,
            GROUP,
            order=300,
        )
    ],
    columns=[
        ReportColumn(
            "membership_status", "membership.report.status", MEMBERSHIP, _status, order=300
        ),
        ReportColumn(
            "membership_until",
            "membership.report.until",
            MEMBERSHIP,
            _until,
            kind="date",
            order=301,
        ),
        ReportColumn(
            "membership_debt", "membership.report.debt", PAYMENT, _debt, kind="number", order=302
        ),
    ],
    prepare=_prepare,
)
