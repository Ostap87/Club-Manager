"""Monthly payments summary: what came in during a month (by method, member club and
plan, compared with the month before), what is owed today and by whom.

Everything is computed from the payments and memberships the actor may see, so a coach
with access to payments gets the summary of their own member clubs.
"""

from __future__ import annotations

import csv
import io
from dataclasses import dataclass, field
from datetime import date
from decimal import Decimal
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.orm import selectinload

from app.core.audit.service import record
from app.core.reports import csv_safe
from app.core.watch import count_export
from app.modules.athletes.models import Athlete
from app.modules.membership import domain
from app.modules.membership.models import Membership, Payment
from app.modules.membership.service import METHODS, MembershipService, Row

ZERO = Decimal("0")
CENT = Decimal("0.01")
OTHER = ""  # key of "no member club" in the breakdown


def parse_month(raw: str | None, today: date) -> date:
    """First day of the month from ``YYYY-MM``; anything else: the current month."""
    try:
        year, month = (int(x) for x in str(raw or "").split("-", 1))
    except ValueError:
        return today.replace(day=1)
    if not (2000 <= year <= today.year + 1 and 1 <= month <= 12):
        return today.replace(day=1)
    return date(year, month, 1)


def month_key(first: date) -> str:
    return f"{first.year:04d}-{first.month:02d}"


@dataclass
class PaymentLine:
    payment: Payment
    athlete: Athlete
    membership: Membership


@dataclass
class Summary:
    month: date  # first day
    currency: str
    lines: list[PaymentLine] = field(default_factory=list)
    received: Decimal = ZERO
    previous: Decimal = ZERO  # received in the month before
    by_method: dict[str, Decimal] = field(default_factory=dict)
    by_club: list[tuple[str, Decimal]] = field(default_factory=list)  # (label, sum)
    by_plan: list[tuple[str, Decimal]] = field(default_factory=list)
    payers: int = 0
    debtors: list[Row] = field(default_factory=list)
    # False when the administrator hid the "debtors" tab from this user: no list of names.
    show_debtors: bool = True
    debt: Decimal = ZERO
    # Payments in another currency than the club's are listed but not added up.
    foreign: int = 0

    @property
    def prev_month(self) -> date:
        return domain.add_months(self.month, -1)

    @property
    def next_month(self) -> date:
        return domain.add_months(self.month, 1)

    @property
    def change(self) -> Decimal:
        return self.received - self.previous

    @property
    def trend(self) -> str:
        """up | down | same, compared with the month before."""
        return "up" if self.change > 0 else ("down" if self.change < 0 else "same")


def _in_month(first: date) -> tuple[Any, Any]:
    return Payment.paid_on >= first, Payment.paid_on < domain.add_months(first, 1)


def _received(svc: MembershipService, first: date) -> Decimal:
    """Sum of the month's payments in the club's currency, in one query."""
    total = svc.session.scalar(
        svc.payments.query()
        .with_only_columns(func.sum(Payment.amount))
        .join(Membership, Membership.id == Payment.membership_id)
        .where(
            *_in_month(first),
            Membership.deleted_at.is_(None),
            Membership.currency == svc.currency,
        )
    )
    return Decimal(str(total or 0)).quantize(CENT)


def _lines(svc: MembershipService, first: date) -> list[PaymentLine]:
    stmt = (
        svc.payments.query()
        .where(*_in_month(first))
        .options(selectinload(Payment.membership))
        .order_by(Payment.paid_on, Payment.created_at)
    )
    payments = list(svc.payments.list(stmt))
    if not payments:
        return []
    athlete_ids = list({p.athlete_id for p in payments})
    athletes: dict[str, Athlete] = {}
    for i in range(0, len(athlete_ids), 500):
        chunk = athlete_ids[i : i + 500]
        athletes.update(
            {a.id: a for a in svc.session.scalars(select(Athlete).where(Athlete.id.in_(chunk)))}
        )
    return [
        PaymentLine(p, athletes[p.athlete_id], p.membership)
        for p in payments
        # A payment of a deleted membership went away with it everywhere else too.
        if p.athlete_id in athletes and p.membership is not None and p.membership.deleted_at is None
    ]


def _sorted(totals: dict[str, Decimal]) -> list[tuple[str, Decimal]]:
    return sorted(totals.items(), key=lambda kv: (-kv[1], kv[0]))


def build(
    svc: MembershipService, first: date, today: date, t: Any, *, show_debtors: bool = True
) -> Summary:
    out = Summary(first, svc.currency, show_debtors=show_debtors)
    out.lines = _lines(svc, first)
    by_club: dict[str, Decimal] = {}
    by_plan: dict[str, Decimal] = {}
    payers: set[str] = set()
    for line in out.lines:
        if line.membership.currency != svc.currency:
            out.foreign += 1
            continue
        amount = Decimal(line.payment.amount)
        out.received += amount
        payers.add(line.athlete.id)
        method = line.payment.method if line.payment.method in METHODS else "other"
        out.by_method[method] = out.by_method.get(method, ZERO) + amount
        club = line.athlete.member_club
        label = club.label if club is not None and club.deleted_at is None else OTHER
        by_club[label] = by_club.get(label, ZERO) + amount
        plan = line.membership.plan.name
        by_plan[plan] = by_plan.get(plan, ZERO) + amount
    out.payers = len(payers)
    out.by_club = [
        (label or t.gettext("membership.summary.no_club"), total)
        for label, total in _sorted(by_club)
    ]
    out.by_plan = _sorted(by_plan)
    out.previous = _received(svc, domain.add_months(first, -1))
    debtors = sorted(svc.rows(today, tab="debtors"), key=lambda r: (-r.debt, r.athlete.sort_name))
    out.debt = sum((r.debt for r in debtors if r.membership.currency == svc.currency), ZERO)
    out.debtors = debtors if show_debtors else []
    return out


def export_csv(svc: MembershipService, summary: Summary, t: Any) -> bytes:
    """The month's payments as CSV (UTF-8 BOM, ``;``, CRLF); the export is audited."""
    buf = io.StringIO()
    w = csv.writer(buf, delimiter=";", lineterminator="\r\n")
    header = (
        "membership.payment.paid_on",
        "membership.field.athlete_id",
        "membership.filter.club",
        "membership.field.plan_id",
        "membership.payment.method",
        "membership.payment.amount",
        "membership.summary.currency",
        "membership.field.note",
    )
    w.writerow([csv_safe(t.gettext(k)) for k in header])
    for line in summary.lines:
        club = line.athlete.member_club
        w.writerow(
            [
                csv_safe(v)
                for v in (
                    line.payment.paid_on.strftime("%d.%m.%Y"),
                    line.athlete.full_name,
                    club.label if club is not None and club.deleted_at is None else "",
                    line.membership.plan.name,
                    t.gettext(f"membership.method.{line.payment.method}"),
                    f"{Decimal(line.payment.amount):.2f}".replace(".", ","),
                    line.membership.currency,
                    line.payment.note or "",
                )
            ]
        )
    record(
        svc.session,
        "export",
        "membership_payment",
        summary=f"payments.csv month={month_key(summary.month)} rows={len(summary.lines)}",
    )
    count_export(svc.session, len({line.athlete.id for line in summary.lines}))
    return ("\ufeff" + buf.getvalue()).encode("utf-8")
