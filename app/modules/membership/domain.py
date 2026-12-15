"""Pure membership rules (no I/O): status, paid/debt, period arithmetic, money format.
Counting trainings against a membership is in ``membership.trainings``."""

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
LOW_SESSIONS = 2  # this many trainings left (or fewer): the membership is running low
DEFAULT_MONTHS = 1


class Status(StrEnum):
    ACTIVE = "active"
    # Ends within EXPIRING_DAYS (today included) or is running low on trainings.
    EXPIRING = "expiring"
    EXPIRED = "expired"
    USED_UP = "used_up"  # every training of the membership is used
    FROZEN = "frozen"


STATUS_BADGE = {
    Status.ACTIVE: "badge-success",
    Status.EXPIRING: "badge-warning",
    Status.EXPIRED: "badge-danger",
    Status.USED_UP: "badge-danger",
    Status.FROZEN: "badge-muted",
}


def running_low(left: int | None, total: int | None) -> bool:
    """One or two trainings are left of a membership somebody has trained on. A fresh
    pass for one or two trainings is not running out on the day it is issued."""
    return left is not None and total is not None and 0 < left <= LOW_SESSIONS and left < total


def status_of(
    end: date, frozen: bool, today: date, left: int | None = None, total: int | None = None
) -> Status:
    """The state of a membership; the first match wins: expired, used up, frozen,
    expiring, active. ``left`` of ``total`` trainings are left; both None for a
    membership by time only (or when trainings are not counted in the club).

    The "frozen" flag has no dates, so it stops the term as it always did: a frozen
    membership does not expire by its date while the flag is set. Freeze periods with
    dates, which move the end date instead, replace the flag later."""
    if end < today and not frozen:
        return Status.EXPIRED
    if left is not None and left <= 0:
        return Status.USED_UP
    if frozen:
        return Status.FROZEN
    if (end - today).days <= EXPIRING_DAYS or running_low(left, total):
        return Status.EXPIRING
    return Status.ACTIVE


def status(m: Membership, today: date, left: int | None = None) -> Status:
    return status_of(m.end_date, m.frozen, today, left, m.sessions_total)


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
