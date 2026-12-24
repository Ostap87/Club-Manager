"""Columns and a filter that membership adds to the athletes report dataset."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from datetime import date
from typing import Any

from sqlalchemy import Select, false, select
from sqlalchemy.orm import Session

from app.core.context import ClubContext
from app.core.i18n import Translator
from app.core.rbac.service import PermissionService
from app.core.reports import DatasetExtension, ReportColumn, ReportFilter, ReportKind, RunContext
from app.modules.athletes.models import Athlete
from app.modules.membership import domain, trainings
from app.modules.membership.models import Membership
from app.modules.membership.service import (
    MEMBERSHIP,
    PAYMENT,
    current_by_athlete,
    debt_number,
    debts_by_athlete,
    totals,
)
from app.modules.membership.trainings import Usage

GROUP = "membership.report.group"
STATES = ("debtors", "expired", "used_up", "expiring", "active", "frozen", "none")


def _live(session: Session, ctx: ClubContext) -> Sequence[Membership]:
    return session.scalars(
        select(Membership).where(Membership.club_id == ctx.club_id, Membership.deleted_at.is_(None))
    ).all()


def _read(rc: RunContext) -> Sequence[Membership]:
    """The live memberships, read once for all the filters of a run."""
    if "membership_live" not in rc.data:
        rc.data["membership_live"] = _live(rc.session, rc.ctx)
    live: Sequence[Membership] = rc.data["membership_live"]
    return live


def _options(session: Session, ctx: ClubContext, t: Translator) -> list[tuple[str, str]]:
    """The states to choose from; who owes, only for those who may read payments."""
    money = PermissionService(session, ctx.actor).can_read(PAYMENT)
    return [
        (s, t.gettext(f"membership.report.state.{s}")) for s in STATES if money or s != "debtors"
    ]


def _list_options(session: Session, ctx: ClubContext, t: Translator) -> list[tuple[str, str]]:
    """In a list who owes is a filter of its own (``_owes``): a debt and a state are chosen
    together. Nothing to choose while the club issues no memberships."""
    if not _issued(session, ctx):
        return []
    return [o for o in _options(session, ctx, t) if o[0] != "debtors"]


def _issued(session: Session, ctx: ClubContext) -> bool:
    return bool(
        session.scalar(
            select(Membership.id)
            .where(Membership.club_id == ctx.club_id, Membership.deleted_at.is_(None))
            .limit(1)
        )
    )


def _debt_options(session: Session, ctx: ClubContext, t: Translator) -> list[tuple[str, str]]:
    return [
        ("yes", t.gettext("membership.filter.owes.yes")),
        ("no", t.gettext("membership.filter.owes.no")),
    ]


def _debt_list_options(session: Session, ctx: ClubContext, t: Translator) -> list[tuple[str, str]]:
    return _debt_options(session, ctx, t) if _issued(session, ctx) else []


def _owes(stmt: Select[Any], value: Any, rc: RunContext) -> Select[Any]:
    ids = list(debts_by_athlete(_read(rc)))
    if value == "yes":
        return stmt.where(Athlete.id.in_(ids))
    return stmt.where(Athlete.id.not_in(ids)) if value == "no" else stmt


def _filter(stmt: Select[Any], value: Any, rc: RunContext) -> Select[Any]:
    current = current_by_athlete(_read(rc))
    today = rc.today
    if value == "none":
        return stmt.where(Athlete.id.not_in(list(current)))
    if value == "debtors":
        # Also in a saved report of somebody else: without the right it finds nobody.
        if not rc.can_read(PAYMENT):
            return stmt.where(false())
        # Who owes for any live membership, an earlier one too.
        ids = list(debts_by_athlete(_read(rc)))
    elif value in ("expired", "used_up", "expiring", "active", "frozen"):
        usage = trainings.usage_of(rc.session, rc.ctx.club_id, current.values())
        ids = [a for a, m in current.items() if trainings.state(m, today, usage.get(m.id)) == value]
    else:
        return stmt
    return stmt.where(Athlete.id.in_(ids))


def _prepare(session: Session, ctx: ClubContext, rows: Sequence[Any]) -> Mapping[str, Any]:
    live = _live(session, ctx) if rows else []
    current = current_by_athlete(live)
    return {
        "membership": current,
        "membership_debts": debts_by_athlete(live),
        "membership_usage": trainings.usage_of(session, ctx.club_id, current.values()),
    }


def _m(a: Athlete, rc: RunContext) -> Membership | None:
    m: Membership | None = rc.data.get("membership", {}).get(a.id)
    return m


def _usage(a: Athlete, rc: RunContext) -> Usage | None:
    m = _m(a, rc)
    usage: Usage | None = rc.data.get("membership_usage", {}).get(m.id) if m else None
    return usage


def _status(a: Athlete, rc: RunContext) -> str | None:
    m = _m(a, rc)
    if m is None:
        return None
    state = trainings.state(m, rc.today, _usage(a, rc))
    return rc.t.gettext(f"membership.status.{state}")


def _sessions_total(a: Athlete, rc: RunContext) -> int | None:
    m = _m(a, rc)
    return m.sessions_total if m else None


def _sessions_used(a: Athlete, rc: RunContext) -> int | None:
    """Used with the trainings over the limit: what the athlete really attended."""
    usage = _usage(a, rc)
    return usage.used + usage.over if usage is not None and usage.counted else None


def _sessions_left(a: Athlete, rc: RunContext) -> int | None:
    usage = _usage(a, rc)
    return usage.left if usage is not None and usage.counted else None


def _until(a: Athlete, rc: RunContext) -> date | None:
    """The last day with the freeze periods, as the list of memberships shows it."""
    m = _m(a, rc)
    return domain.ends_on(m, rc.today) if m else None


def _debt(a: Athlete, rc: RunContext) -> Any:
    """Everything the athlete owes for the live memberships, the earlier ones too. One
    number: in the currency of the current membership, or else in the one the debt is
    in (two currencies do not fit a column)."""
    m = _m(a, rc)
    if m is None:
        return None
    owed = totals(rc.data.get("membership_debts", {}).get(a.id, []))
    return debt_number(owed, m.currency)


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
            list_filter=True,
            section="money",
            list_options=_list_options,
        ),
        ReportFilter(
            "owes",
            "membership.filter.owes",
            "choice",
            PAYMENT,
            _owes,
            _debt_options,
            GROUP,
            order=301,
            list_filter=True,
            section="money",
            list_options=_debt_list_options,
        ),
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
        ReportColumn(
            "membership_sessions",
            "membership.report.sessions",
            MEMBERSHIP,
            _sessions_total,
            kind="number",
            order=303,
        ),
        ReportColumn(
            "membership_sessions_used",
            "membership.report.sessions_used",
            MEMBERSHIP,
            _sessions_used,
            kind="number",
            order=304,
        ),
        ReportColumn(
            "membership_sessions_left",
            "membership.report.sessions_left",
            MEMBERSHIP,
            _sessions_left,
            kind="number",
            order=305,
        ),
    ],
    prepare=_prepare,
)


KINDS = [
    ReportKind(
        "memberships",
        "membership.report.kind.memberships",
        "membership.report.kind.memberships.about",
        columns=(
            "name",
            "membership_status",
            "membership_until",
            "membership_sessions_left",
            "membership_debt",
            "phone",
        ),
        filters=("membership_state", "club"),
        needs=("membership_state",),
        preset={"status": ["active", "paused"]},
        sort="membership_until",
        icon="wallet",
        order=40,
    )
]
