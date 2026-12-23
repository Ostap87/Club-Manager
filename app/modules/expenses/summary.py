"""The card «Доходи й витрати» of the monthly summary (extension point ``summary.section``).

The summary module does not know about expenses; this module contributes the card, so
with the module switched off (or without the right to read expenses) the page, the API
and the letter are what they were. The letter is built with each recipient's own rights,
so this check is the one that keeps expenses from anybody without ``expense.read``.

Income is «Отримано за місяць» of «Оплати за місяць» (``membership.summary.build``), and
is shown, with the difference, only to a viewer who sees the payments of the whole club:
expenses belong to the club as a whole, while a coach reads only the payments of the
coach's own member clubs, and a difference of the two would be a wrong number.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date
from decimal import Decimal
from typing import Any

from sqlalchemy.orm import Session

from app.core.context import ClubContext
from app.core.i18n import Translator, get_translator
from app.core.money import fmt_money
from app.core.rbac.service import PermissionService
from app.core.storage import storage_settings
from app.core.ui import blocked_path
from app.modules.expenses.service import EXPENSE, ExpenseService, month_key
from app.modules.summary.extensions import SUMMARY_SECTION, SectionData, SummarySection
from app.modules.summary.service import module_on

__all__ = ["SECTIONS", "SUMMARY_SECTION"]

PAGE = "/expenses"
MINUS = "\u2212"


@dataclass(frozen=True)
class _Pair:
    value: Decimal
    previous: Decimal


def _income(session: Session, ctx: ClubContext, first: date) -> _Pair | None:
    """What came in during the month and the month before; None when the viewer does not
    see the payments of the whole club."""
    if not ctx.actor.is_admin or not module_on(session, ctx, "membership"):
        return None
    from app.modules.membership import summary as payments
    from app.modules.membership.service import MEMBERSHIP, PAYMENT, MembershipService

    perms = PermissionService(session, ctx.actor)
    if not (perms.can_read(MEMBERSHIP) and perms.can_read(PAYMENT)):
        return None
    settings = storage_settings()
    s = payments.build(
        MembershipService(session, ctx, perms, settings.currency),
        first,
        ctx.today(),
        get_translator(settings.default_locale),
        show_debtors=False,
    )
    return _Pair(s.received, s.previous)


def _money(value: Decimal, currency: str) -> str:
    text = fmt_money(abs(value), currency)
    return MINUS + text if value < 0 else text


def _figure(pair: _Pair, currency: str) -> dict[str, Any]:
    change = pair.value - pair.previous
    return {
        "value": f"{pair.value:.2f}",
        "previous": f"{pair.previous:.2f}",
        "change": f"{change:.2f}",
        "trend": "up" if change > 0 else ("down" if change < 0 else "same"),
        "display": {
            "value": _money(pair.value, currency),
            "previous": _money(pair.previous, currency),
            "change": fmt_money(abs(change), currency),
        },
    }


def build(session: Session, ctx: ClubContext, first: date) -> SectionData | None:
    if not PermissionService(session, ctx.actor).can_read(EXPENSE):
        return None
    month = ExpenseService(session, ctx).month(first)
    if not month.total and not month.previous:
        return None  # the club does not record expenses
    currency = month.currency
    spent = _Pair(month.total, month.previous)
    income = _income(session, ctx, first)
    balance = (
        _Pair(income.value - spent.value, income.previous - spent.previous) if income else None
    )
    return {
        "currency": currency,
        "income": _figure(income, currency) if income else None,
        "expenses": _figure(spent, currency),
        "balance": _figure(balance, currency) if balance else None,
        "by_category": [
            {
                "category_id": c.category.id,
                "name": c.category.name,
                "amount": f"{c.amount:.2f}",
                "display": fmt_money(c.amount, currency),
            }
            for c in month.by_category
        ],
        "link": None
        if blocked_path(session, ctx.actor, PAGE)
        else f"{PAGE}?month={month_key(first)}",
    }


def lines(data: SectionData, t: Translator) -> list[str]:
    """The letter: totals only."""
    return [
        t.gettext(
            f"expenses.summary.{key}_line",
            value=data[key]["display"]["value"],
            previous=data[key]["display"]["previous"],
        )
        for key in ("income", "expenses", "balance")
        if data[key]
    ]


SECTIONS = [
    SummarySection(
        "expenses",
        "expenses.summary.title",
        "expenses/_summary.html",
        build,
        lines,
        order=35,
        icon="wallet",
    )
]
