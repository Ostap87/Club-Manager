"""The personal cabinet: the athlete's membership, what is left to pay and how to pay the
club."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date
from decimal import Decimal
from typing import Any
from urllib.parse import urlsplit

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.config import get_settings
from app.core.context import ClubContext
from app.core.i18n import Translator, get_translator
from app.modules.athletes.extensions import PORTAL_PAYMENT, PortalBrief, PortalCard
from app.modules.athletes.models import Athlete
from app.modules.membership import domain, freezes
from app.modules.membership.domain import Status
from app.modules.membership.models import Membership, Payment
from app.modules.membership.payment_details import (
    details_for,
    grouped,
    paid_month,
    purpose_for,
)
from app.modules.membership.service import (
    Debt,
    Standing,
    debts_by_athlete,
    money_text,
    standings,
    totals,
)

RECENT = 6  # payments that are seen at once; the older ones open below


@dataclass(frozen=True)
class Paid:
    """A payment as the family sees it."""

    paid_on: date
    amount: Decimal
    currency: str
    method: str
    plan: str  # the membership it is for, with its term
    starts: date
    ends: date


def _own(
    session: Session, club_id: str, athlete: Athlete, today: date
) -> tuple[Standing | None, list[Debt]]:
    """The athlete's current membership with the next one, and everything still to pay:
    for them and for the earlier ones (a debt does not go away when the next membership is
    issued)."""
    own = session.scalars(
        select(Membership).where(
            Membership.club_id == club_id,
            Membership.athlete_id == athlete.id,
            Membership.deleted_at.is_(None),
        )
    ).all()
    found = standings(session, club_id, own, today).get(athlete.id)
    return found, debts_by_athlete(own).get(athlete.id, [])


def card(session: Session, club_id: str, athlete: Athlete, today: date) -> dict[str, Any] | None:
    # The last day and "frozen now" depend on what day it is in the club: ``today`` is
    # the club's day, handed in by the cabinet.
    found, debts = _own(session, club_id, athlete, today)
    if found is None:
        return None
    # Only this athlete's own membership and its own numbers: no list of trainings.
    current, status = found.current, found.status
    # "To pay" is everything: this membership and the others. In the membership's
    # currency it is one number (to copy into the bank's form); money owed in another
    # currency is named beside it.
    owed = totals(debts)
    debt = owed.pop(current.currency, Decimal("0"))
    earlier = totals(d for d in debts if d[0].id != current.id and d[0].start_date <= today)
    ahead = totals(d for d in debts if d[0].id != current.id and d[0].start_date > today)
    return {
        "m": current,
        # The freeze: whether it is frozen now and until when, and the last day with it.
        "fz": freezes.overview(current, today),
        "usage": found.usage,
        "next": found.next,  # the one that begins after it, issued in advance
        "status": status.value,
        "badge": domain.STATUS_BADGE[status],
        "debt": domain.fmt_money(debt, current.currency) if debt > 0 else "",
        "debt_plain": f"{debt:.2f}" if debt > 0 else "",
        "debt_other": money_text(owed),  # in other currencies
        "debt_earlier": money_text(earlier, current.currency),  # of it: the earlier ones
        "debt_next": money_text(ahead, current.currency),  # and those issued in advance
    }


def brief(
    session: Session, ctx: ClubContext, athlete: Athlete, card: dict[str, Any], t: Translator
) -> list[PortalBrief]:
    """What is to be paid, and a membership that has run out or soon will."""
    lines = []
    to_pay = " + ".join(x for x in (card["debt"], card["debt_other"]) if x)
    if to_pay and not card.get("parents_pay"):  # a minor's own cabinet: the parents see it
        lines.append(PortalBrief(t.gettext("membership.portal.brief.debt", sum=to_pay), "danger"))
    status, usage, fz = card["status"], card["usage"], card["fz"]
    until = f"{fz.end:%d.%m.%Y}"
    if status == Status.EXPIRED:
        lines.append(
            PortalBrief(t.gettext("membership.portal.brief.expired", date=until), "danger")
        )
    elif status == Status.USED_UP:
        lines.append(PortalBrief(t.gettext("membership.portal.brief.used_up"), "danger"))
    elif status == Status.EXPIRING:
        soon = (fz.end - ctx.today()).days <= domain.EXPIRING_DAYS
        text = (
            t.gettext("membership.portal.brief.expiring", date=until)
            if soon or usage is None
            else t.ngettext("membership.portal.brief.left", usage.left)
        )
        lines.append(PortalBrief(text, "warning"))
    elif status == Status.UPCOMING:
        starts = f"{card['m'].start_date:%d.%m.%Y}"
        lines.append(PortalBrief(t.gettext("membership.portal.brief.upcoming", date=starts)))
    elif status == Status.FROZEN:
        lines.append(PortalBrief(t.gettext("membership.portal.brief.frozen")))
    return lines


def out(card: dict[str, Any]) -> dict[str, Any]:
    m, usage, after = card["m"], card["usage"], card["next"]
    return {
        "plan": m.plan.name,
        "status": card["status"],
        "starts_on": m.start_date.isoformat(),
        "ends_on": card["fz"].end.isoformat(),
        "next": {"plan": after.plan.name, "starts_on": after.start_date.isoformat()}
        if after
        else None,
        "trainings_left": usage.left if usage and usage.counted else None,
        "trainings_total": usage.total if usage else None,
        # Everything owed in ``currency``: this membership and the earlier ones.
        "to_pay": None if card.get("parents_pay") else card["debt_plain"] or "0.00",
        "currency": m.currency,
    }


def details_card(
    session: Session, club_id: str, athlete: Athlete, today: date
) -> dict[str, Any] | None:
    """How to pay the club, with the purpose ready for this athlete; None while the club has
    not filled it in."""
    details = details_for(session, club_id, athlete)
    if details is None:
        return None
    found, debts = _own(session, club_id, athlete, today)
    current = found.current if found else None
    # The money is for the membership that owes: the current one, else the oldest of the
    # others (an earlier one, or the next one issued in advance).
    owing = [m for m, _ in debts]
    owes: Membership | None = None
    if owing:
        oldest = min(owing, key=lambda m: (m.start_date, m.id))
        owes = next((m for m in owing if current is not None and m.id == current.id), oldest)
    month = paid_month(
        today,
        owes.start_date if owes else None,
        freezes.overview(current, today).end if current else None,
        owes is not None,
    )
    by_bank = details.iban or details.card_number
    t = get_translator(get_settings().default_locale)
    return {
        "d": details,
        "host": urlsplit(details.pay_url or "").hostname or "",
        "iban": grouped(details.iban),
        "card_number": grouped(details.card_number),
        "purpose": purpose_for(details, athlete, month, t) if by_bank or details.pay_url else "",
    }


def details_out(card: dict[str, Any]) -> dict[str, Any]:
    if card.get("parents_pay"):  # a minor's own cabinet: the parents see how to pay
        return {"parents_pay": True}
    details = card["d"]
    names = ("recipient", "iban", "tax_code", "bank", "card_number", "pay_url", "note")
    return {**{n: getattr(details, n) for n in names}, "purpose": card["purpose"]}


def history_card(
    session: Session, club_id: str, athlete: Athlete, today: date
) -> dict[str, Any] | None:
    """What was paid for this athlete, the newest first; None before the first membership.
    Never the staff's note nor who recorded it: neither is handed to the template."""
    own = (Membership.club_id == club_id, Membership.athlete_id == athlete.id)
    live = Membership.deleted_at.is_(None)
    rows = session.execute(
        select(Payment, Membership)
        .join(Membership, Membership.id == Payment.membership_id)
        .where(*own, live, Payment.club_id == club_id, Payment.deleted_at.is_(None))
        .order_by(Payment.paid_on.desc(), Payment.id.desc())
    ).all()
    if not rows and session.scalar(select(Membership.id).where(*own, live).limit(1)) is None:
        return None
    paid = [
        Paid(
            p.paid_on,
            p.amount,
            m.currency,
            p.method,
            m.plan.name,
            m.start_date,
            domain.ends_on(m, today),  # with the freezes, as on the card of the membership
        )
        for p, m in rows
    ]
    return {"recent": paid[:RECENT], "older": paid[RECENT:], "money": domain.fmt_money}


def history_out(card: dict[str, Any]) -> dict[str, Any]:
    if card.get("parents_pay"):  # the same rule as for the debt
        return {"parents_pay": True}
    return {
        "payments": [
            {
                "paid_on": p.paid_on.isoformat(),
                "amount": f"{p.amount:.2f}",
                "currency": p.currency,
                "method": p.method,
                "plan": p.plan,
                "starts_on": p.starts.isoformat(),
                "ends_on": p.ends.isoformat(),
            }
            for p in (*card["recent"], *card["older"])
        ]
    }


CARD = PortalCard(
    key="membership",
    label_key="membership.portal.title",
    template="membership/_portal.html",
    context=card,
    icon="wallet",
    order=30,
    section=PORTAL_PAYMENT,
    brief=brief,
    out=out,
)

DETAILS = PortalCard(
    key="payment_details",
    label_key="membership.pay.title",
    template="membership/_portal_pay.html",
    context=details_card,
    icon="document",
    order=31,
    section=PORTAL_PAYMENT,
    out=details_out,
)

HISTORY = PortalCard(
    key="payments",
    label_key="membership.payment.history",
    template="membership/_portal_history.html",
    context=history_card,
    icon="history",
    order=33,
    section=PORTAL_PAYMENT,
    out=history_out,
)
