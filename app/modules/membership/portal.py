"""The personal cabinet: the athlete's membership, what is left to pay and how to pay the
club."""

from __future__ import annotations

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
from app.modules.membership.models import Membership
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
    begun = current.start_date
    earlier = totals(d for d in debts if d[0].id != current.id and d[0].start_date <= begun)
    ahead = totals(d for d in debts if d[0].start_date > begun)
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
    # With the current one paid and the next one not, the money is for the next one.
    owing = {m.id for m, _ in debts}
    after = found.next if found else None
    paid_for = current
    if current is not None and after is not None and current.id not in owing and after.id in owing:
        paid_for = after
    month = paid_month(
        today,
        paid_for.start_date if paid_for else None,
        freezes.overview(current, today).end if current else None,
        paid_for is not None and bool(debts),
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
