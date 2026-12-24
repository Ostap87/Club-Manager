"""Dashboard widget and athlete profile section of the membership module."""

from __future__ import annotations

from decimal import Decimal
from typing import Any

from sqlalchemy.orm import Session

from app.core.config import get_settings
from app.core.context import ClubContext
from app.core.rbac.service import PermissionService
from app.core.ui import shown
from app.modules.athletes.models import Athlete
from app.modules.membership import domain, family_discount, freezes
from app.modules.membership.domain import Status
from app.modules.membership.service import (
    PAYMENT,
    UI_DEBTORS,
    MembershipService,
    debts_by_athlete,
    money_text,
    standings,
    totals,
)


def overview(db: Session, ctx: ClubContext) -> dict[str, Any]:
    perms = PermissionService(db, ctx.actor)
    svc = MembershipService(db, ctx, perms, get_settings().currency)
    # With those who left and still owe: they count among the debtors only.
    rows = svc.rows(ctx.today(), with_left=True)
    owing = [r for r in rows if r.owes]
    # A sum per currency (as the payments summary: money of two currencies is not one
    # number), the club's first.
    debt = money_text(totals(d for r in owing for d in r.debts), svc.currency)
    rows = [r for r in rows if not r.left]
    return {
        "expired": sum(1 for r in rows if r.status == Status.EXPIRED),
        # Shown only in a club that counts trainings; "expiring" then also counts the
        # memberships with one or two trainings left.
        "has_sessions": svc.has_sessions(),
        "used_up": sum(1 for r in rows if r.status == Status.USED_UP),
        "expiring": sum(1 for r in rows if r.status == Status.EXPIRING),
        "debtors": len(owing),
        "debt": debt or domain.fmt_money(Decimal("0"), svc.currency),
        # Who owes is not shown to somebody the list of debtors is hidden from.
        "can_pay": perms.can_read(PAYMENT) and shown(db, ctx.actor, UI_DEBTORS),
    }


def profile(db: Session, ctx: ClubContext, athlete: Athlete) -> dict[str, Any]:
    perms = PermissionService(db, ctx.actor)
    svc = MembershipService(db, ctx, perms)
    today = ctx.today()
    history = svc.history(athlete.id)
    found = standings(db, ctx.club_id, history, today).get(athlete.id)
    current = found.current if found else None
    money = perms.can_read(PAYMENT)
    owed = debts_by_athlete(history).get(athlete.id, []) if money else []
    earlier = [d for d in owed if current is None or d[0].id != current.id]
    payments = (
        sorted(
            (p for m in history for p in m.payments if p.deleted_at is None),
            key=lambda p: p.paid_on,
            reverse=True,
        )
        if perms.can_read(PAYMENT)
        else []
    )
    currency = {m.id: m.currency for m in history}
    given = family_discount.discount_for(db, ctx.club_id, athlete.id)
    return {
        "family_percent": family_discount.fmt_percent(given.percent)
        if given and given.percent is not None
        else "",
        "athlete": athlete,
        "m": current,
        "status": found.status if found else None,
        # The memberships issued in advance, and the one a further one would follow.
        "ahead": found.ahead if found else (),
        "last": found.last if found else None,
        "fz": freezes.overview(current, today) if current else None,
        "usage": found.usage if found else None,
        "badge": domain.STATUS_BADGE,
        "paid": domain.fmt_money(domain.paid(current), current.currency) if current else "",
        "debt": domain.debt(current) if current else Decimal("0"),
        "debt_text": domain.fmt_money(domain.debt(current), current.currency) if current else "",
        "price": domain.fmt_money(current.price, current.currency) if current else "",
        # What is still owed for the other memberships, each with its own page.
        "only_earlier": all(m.start_date <= current.start_date for m, _ in earlier)
        if current
        else True,
        "earlier": [(m, domain.fmt_money(sum_, m.currency)) for m, sum_ in earlier],
        "payments": [
            (p, domain.fmt_money(p.amount, currency[p.membership_id])) for p in payments[:10]
        ],
        "can_pay": perms.can_read(PAYMENT),
        "can_record": perms.can(f"{PAYMENT}.create"),
        "can_create": perms.decision("membership.create").value != "deny",
    }
