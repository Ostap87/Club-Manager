"""Monthly payments summary: what came in during a month (by method, member club and
plan, compared with the month before), what is owed today and by whom.

Everything is computed from the payments and memberships the actor may see, so a coach
with access to payments gets the summary of their own member clubs.
"""

from __future__ import annotations

import csv
import io
from dataclasses import dataclass, field, replace
from datetime import date
from decimal import Decimal
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.orm import selectinload

from app.core.audit.service import record
from app.core.reports import csv_safe
from app.core.search import matches, words
from app.core.watch import count_export
from app.modules.athletes import queries
from app.modules.athletes.models import Athlete
from app.modules.membership import domain
from app.modules.membership.models import Membership, Payment
from app.modules.membership.service import METHODS, MembershipService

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
    # The athlete's card is in the trash: the money still counts, and the name is for
    # those who may open the trash (``name`` is empty for everybody else).
    in_trash: bool = False
    name: str = ""
    # The viewer can open the membership (not: a card in the trash, or a deleted
    # membership for somebody who is not an administrator).
    link: bool = True


@dataclass
class DebtLine:
    """One membership that is not paid in full, as the list of debtors shows it."""

    membership: Membership
    debt: Decimal
    paid: Decimal
    ends: date  # its last day with the freeze periods
    # Not the person's current membership: "earlier", or "next" (issued in advance).
    other: str = ""

    @property
    def earlier(self) -> bool:
        return self.other != ""


@dataclass
class Debtor:
    """What one person owes in one currency: the memberships it is for, the current
    one first. ``left``: the athlete left the club and still owes."""

    athlete: Athlete
    currency: str
    debt: Decimal
    debts: list[DebtLine]
    left: bool = False

    @property
    def membership(self) -> Membership:
        """The membership to open for the payment: the latest one that is not paid."""
        return self.debts[0].membership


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
    debtors: list[Debtor] = field(default_factory=list)
    # False when the administrator hid the "debtors" tab from this user: no list of names.
    show_debtors: bool = True
    debt: Decimal = ZERO
    # Payments in another currency than the club's are listed but not added up.
    foreign: int = 0

    @property
    def people(self) -> int:
        """How many people owe (a person who owes in two currencies has two lines)."""
        return len({d.athlete.id for d in self.debtors})

    @property
    def counted(self) -> int:
        """The payments the sums are made of: those in the club's currency."""
        return len(self.lines) - self.foreign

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
        svc.payments.income()
        .with_only_columns(func.sum(Payment.amount))
        .join(Membership, Membership.id == Payment.membership_id)
        .where(*_in_month(first), Membership.currency == svc.currency)
    )
    return Decimal(str(total or 0)).quantize(CENT)


def _lines(svc: MembershipService, first: date) -> list[PaymentLine]:
    stmt = (
        svc.payments.income()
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
    # Money received stays received: a payment counts whatever happened afterwards to
    # its membership or to the athlete's card. Whose card is in the trash is named only
    # to those who may open the trash.
    admin = svc.ctx.actor.is_admin
    out = []
    for p in payments:
        a = athletes.get(p.athlete_id)
        if a is None or p.membership is None:
            continue
        gone = a.deleted_at is not None
        name = a.full_name if admin or not gone else ""
        link = not gone and (admin or p.membership.deleted_at is None)
        out.append(PaymentLine(p, a, p.membership, gone, name, link))
    return out


def _other(m: Membership, current: Membership, today: date) -> str:
    """Which membership of the person it is: "" the current one, else earlier or next."""
    if m.id == current.id:
        return ""
    return "next" if m.start_date > today else "earlier"


def _debtors(svc: MembershipService, today: date) -> list[Debtor]:
    """Who owes, a line per person and currency, the largest debt first."""
    out = []
    for r in svc.rows(today, tab="debtors"):
        for currency, owed in r.owed.items():
            debts = [
                DebtLine(
                    m,
                    debt,
                    domain.paid(m),
                    domain.ends_on(m, today),
                    _other(m, r.membership, today),
                )
                for m, debt in r.debts
                if m.currency == currency
            ]
            out.append(Debtor(r.athlete, currency, owed, debts, r.left))
    return sorted(out, key=lambda d: (-d.debt, d.athlete.sort_name, d.currency))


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
    out.received = out.received.quantize(CENT)  # "0.00", not "0", when nothing came in
    out.payers = len(payers)
    out.by_club = [
        (label or t.gettext("membership.summary.no_club"), total)
        for label, total in _sorted(by_club)
    ]
    out.by_plan = _sorted(by_plan)
    out.previous = _received(svc, domain.add_months(first, -1))
    debtors = _debtors(svc, today)
    out.debt = sum((d.debt for d in debtors if d.currency == svc.currency), ZERO).quantize(CENT)
    out.debtors = debtors if show_debtors else []
    return out


def search(
    svc: MembershipService, summary: Summary, q: str, t: Any
) -> tuple[list[Debtor], list[PaymentLine]]:
    """The rows of the two tables that answer the search line: the name of the athlete, the
    plan, the method of the payment. The sums of the page stay those of the month. A card
    whose name the viewer is not told is not found by it."""
    if not q.strip():
        return summary.debtors, summary.lines
    terms = words(q)

    def found(*texts: str | None) -> bool:
        return bool(terms) and matches(terms, *texts)

    asked = queries.search(
        q,
        contacts=svc.perms.can_read("athlete.contacts"),
        births=svc.perms.can_read("athlete.core"),
    )
    stmt = select(Athlete.id).where(
        Athlete.club_id == svc.ctx.club_id, Athlete.deleted_at.is_(None), asked
    )
    people = set(svc.session.scalars(queries.scoped(stmt, svc.ctx)))
    debtors = []
    for d in summary.debtors:
        debts = [
            x
            for x in d.debts
            if d.athlete.id in people or found(d.athlete.search_text, x.membership.plan.name)
        ]
        if debts:
            debtors.append(replace(d, debts=debts))
    lines = [
        line
        for line in summary.lines
        if (line.name and line.athlete.id in people)
        or found(
            line.athlete.search_text if line.name else None,
            line.membership.plan.name,
            t.gettext(f"membership.method.{line.payment.method}"),
        )
    ]
    return debtors, lines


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
                    line.name + (f" ({t.gettext('membership.summary.in_trash')})" * line.in_trash),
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
