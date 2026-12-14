"""Pure membership rules (no I/O): status, paid/debt, period arithmetic, money format."""

from __future__ import annotations

import calendar
from datetime import date, timedelta
from decimal import Decimal
from enum import StrEnum
from typing import TYPE_CHECKING

from app.core.money import CENT, NBSP, fmt_money, parse_money

if TYPE_CHECKING:
    from app.modules.membership.models import Membership

EXPIRING_DAYS = 7
DEFAULT_MONTHS = 1


class Status(StrEnum):
    ACTIVE = "active"
    EXPIRING = "expiring"  # ends within EXPIRING_DAYS (today included)
    EXPIRED = "expired"
    FROZEN = "frozen"


STATUS_BADGE = {
    Status.ACTIVE: "badge-success",
    Status.EXPIRING: "badge-warning",
    Status.EXPIRED: "badge-danger",
    Status.FROZEN: "badge-muted",
}


def status_of(end: date, frozen: bool, today: date) -> Status:
    if frozen:
        return Status.FROZEN
    if end < today:
        return Status.EXPIRED
    if (end - today).days <= EXPIRING_DAYS:
        return Status.EXPIRING
    return Status.ACTIVE


def status(m: Membership, today: date) -> Status:
    return status_of(m.end_date, m.frozen, today)


def paid(m: Membership) -> Decimal:
    return sum((p.amount for p in m.payments if p.deleted_at is None), Decimal("0"))


def debt(m: Membership) -> Decimal:
    """Outstanding amount (never negative; overpayment is not debt)."""
    return max(Decimal(m.price) - paid(m), Decimal("0"))


def add_months(d: date, months: int) -> date:
    y, m = divmod(d.month - 1 + months, 12)
    year, month = d.year + y, m + 1
    return date(year, month, min(d.day, calendar.monthrange(year, month)[1]))


def period_end(start: date, months: int | None) -> date:
    """Last day of a period of ``months`` months starting on ``start``."""
    return add_months(start, months or DEFAULT_MONTHS) - timedelta(days=1)


__all__ = ["CENT", "NBSP", "fmt_money", "parse_money"]  # kept here for the module's callers
