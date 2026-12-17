"""Money of a month: the totals of the payments summary of the membership module.

Imported only while the membership module is installed and switched on. Nothing is
summed here: the figures come from ``membership.summary.build`` (payments the viewer
may see, so a coach gets those of his member clubs) and its debt (``domain.debt`` of
every current membership), the same numbers as the page «Оплати за місяць».
"""

from __future__ import annotations

from datetime import date

from sqlalchemy.orm import Session

from app.core.context import ClubContext
from app.core.i18n import get_translator
from app.core.money import fmt_money
from app.core.rbac.service import PermissionService
from app.core.storage import storage_settings
from app.core.ui import blocked_path
from app.modules.membership import summary as payments
from app.modules.membership.service import MEMBERSHIP, PAYMENT, MembershipService
from app.modules.summary.extensions import SectionData
from app.modules.summary.service import month_key

PAGE = "/membership/summary"


def build(session: Session, ctx: ClubContext, first: date) -> SectionData | None:
    perms = PermissionService(session, ctx.actor)
    # As the payments summary itself: plans and prices are membership data too.
    if not (perms.can_read(MEMBERSHIP) and perms.can_read(PAYMENT)):
        return None
    settings = storage_settings()
    svc = MembershipService(session, ctx, perms, settings.currency)
    s = payments.build(
        svc, first, ctx.today(), get_translator(settings.default_locale), show_debtors=False
    )
    if not s.received and not s.previous and not s.debt:
        return None
    link = f"{PAGE}?month={month_key(first)}"
    return {
        "currency": s.currency,
        "received": str(s.received),
        "previous": str(s.previous),
        "change": str(s.change),
        "trend": s.trend,
        "debt": str(s.debt),
        "payments": len([line for line in s.lines if line.membership.currency == s.currency]),
        "payers": s.payers,
        "display": {
            "received": fmt_money(s.received, s.currency),
            "previous": fmt_money(s.previous, s.currency),
            "change": fmt_money(abs(s.change), s.currency),
            "debt": fmt_money(s.debt, s.currency),
        },
        "link": None if blocked_path(session, ctx.actor, PAGE) else link,
    }
