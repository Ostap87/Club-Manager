"""Dashboard widget and athlete profile section of the membership module."""

from __future__ import annotations

from decimal import Decimal
from typing import Any

from sqlalchemy.orm import Session

from app.core.context import ClubContext
from app.core.rbac.service import PermissionService
from app.modules.athletes.models import Athlete
from app.modules.membership import domain, freezes, trainings
from app.modules.membership.domain import Status
from app.modules.membership.service import PAYMENT, MembershipService, current_by_athlete


def overview(db: Session, ctx: ClubContext) -> dict[str, Any]:
    perms = PermissionService(db, ctx.actor)
    svc = MembershipService(db, ctx, perms)
    rows = svc.rows(ctx.today())
    debt = sum((r.debt for r in rows), Decimal("0"))
    return {
        "expired": sum(1 for r in rows if r.status == Status.EXPIRED),
        # Shown only in a club that counts trainings; "expiring" then also counts the
        # memberships with one or two trainings left.
        "has_sessions": svc.has_sessions(),
        "used_up": sum(1 for r in rows if r.status == Status.USED_UP),
        "expiring": sum(1 for r in rows if r.status == Status.EXPIRING),
        "debtors": sum(1 for r in rows if r.debt > 0),
        "debt": domain.fmt_money(debt),
        "can_pay": perms.can_read(PAYMENT),
    }


def profile(db: Session, ctx: ClubContext, athlete: Athlete) -> dict[str, Any]:
    perms = PermissionService(db, ctx.actor)
    svc = MembershipService(db, ctx, perms)
    today = ctx.today()
    history = svc.history(athlete.id)
    # The one that ends last, by its end date with the freeze periods.
    current = current_by_athlete(history, today).get(athlete.id)
    usage = svc.usage([current]).get(current.id) if current else None
    payments = (
        sorted(
            (p for m in history for p in m.payments if p.deleted_at is None),
            key=lambda p: p.paid_on,
            reverse=True,
        )
        if perms.can_read(PAYMENT)
        else []
    )
    return {
        "athlete": athlete,
        "m": current,
        "status": trainings.state(current, today, usage) if current else None,
        "fz": freezes.overview(current, today) if current else None,
        "usage": usage,
        "badge": domain.STATUS_BADGE,
        "paid": domain.fmt_money(domain.paid(current), current.currency) if current else "",
        "debt": domain.debt(current) if current else Decimal("0"),
        "debt_text": domain.fmt_money(domain.debt(current), current.currency) if current else "",
        "price": domain.fmt_money(current.price, current.currency) if current else "",
        "payments": [
            (p, domain.fmt_money(p.amount, current.currency if current else "UAH"))
            for p in payments[:10]
        ],
        "can_pay": perms.can_read(PAYMENT),
        "can_record": perms.can(f"{PAYMENT}.create"),
        "can_create": perms.decision("membership.create").value != "deny",
    }
