"""Pure membership rules (no I/O): status, freeze periods and the end date they give,
paid/debt, period arithmetic, money format. Counting trainings against a membership is
in ``membership.trainings``."""

from __future__ import annotations

import calendar
from collections.abc import Iterable
from dataclasses import dataclass
from datetime import date, timedelta
from decimal import Decimal
from enum import StrEnum
from typing import TYPE_CHECKING

from app.core.money import CENT, NBSP, fmt_money, parse_money

if TYPE_CHECKING:
    from app.modules.membership.models import Membership

EXPIRING_DAYS = 7
LOW_SESSIONS = 2  # this many trainings left (or fewer): the membership is running low
# News older than this many days is not told any more (a membership that ran low or was
# used up). Three days let a sheet filled in after a weekend still count.
FRESH_DAYS = 3
DEFAULT_MONTHS = 1
# Every date the module takes (a term, a freeze, a payment, a discount's days) lies in
# these years: a typed "0001" or "2206" is a slip, and a far year would overflow the
# arithmetic of the terms. The same range as the private trainings have.
FIRST_YEAR, LAST_YEAR = 2000, 2100
OUT_OF_RANGE = "membership.error.date_range"


def in_range(day: date) -> bool:
    return FIRST_YEAR <= day.year <= LAST_YEAR


def shift(day: date, days: int) -> date:
    """``day`` moved by ``days``; where a date ends (year 1, year 9999) it stays at the
    edge. A row from before the range was checked (a membership "for ever" that ends on
    9999-12-31 and is frozen) must not take a page down with an overflow."""
    try:
        return day + timedelta(days=days)
    except OverflowError:
        return date.max if days > 0 else date.min


class Status(StrEnum):
    # The term has not begun: paid or issued in advance, nobody trains on it yet.
    UPCOMING = "upcoming"
    ACTIVE = "active"
    # Ends within EXPIRING_DAYS (today included) or is running low on trainings.
    EXPIRING = "expiring"
    EXPIRED = "expired"
    USED_UP = "used_up"  # every training of the membership is used
    FROZEN = "frozen"


STATUS_BADGE = {
    Status.UPCOMING: "badge-info",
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


@dataclass(frozen=True)
class Span:
    """A freeze period as the arithmetic sees it: the first and the last frozen day
    (``end`` None: open, frozen until somebody ends it)."""

    start: date
    end: date | None = None

    def covers(self, day: date) -> bool:
        return self.start <= day and (self.end is None or day <= self.end)

    def days(self, today: date) -> int:
        """Frozen days so far. A period with an end counts whole, a planned one too: its
        days are known and the term is longer by them at once. An open period counts
        from its first day through yesterday: today is not over, so the end date moves
        by one day each day, and ending the freeze today (yesterday becomes the last
        frozen day) leaves the end date where it is."""
        if self.end is not None:
            return (self.end - self.start).days + 1
        return max((today - self.start).days, 0)


def frozen_days(spans: Iterable[Span], today: date) -> int:
    return sum(s.days(today) for s in spans)


def effective_end(end: date, spans: Iterable[Span], today: date) -> date:
    """The last day of a membership: the date that was entered plus the frozen days so
    far. Nothing of it is stored, so a corrected or removed period moves it at once and
    a period is never counted twice."""
    return shift(end, frozen_days(spans, today))


def known_end(end: date, spans: Iterable[Span]) -> date:
    """The last day as far as it does not depend on today: the periods with an end
    only. The trainings count uses it (an open period freezes every day from its start
    on, so nothing after it is counted anyway), and it keeps "which of two memberships
    ends earlier" from changing by itself from one day to the next."""
    return shift(end, sum(s.days(end) for s in spans if s.end is not None))


def frozen_on(spans: Iterable[Span], day: date) -> Span | None:
    return next((s for s in spans if s.covers(day)), None)


@dataclass(frozen=True)
class Broken:
    """Which rule a set of periods breaks (``check_spans``) and where: ``span`` is the
    period that does not fit, ``other`` the earlier one it shares a day with."""

    rule: str
    span: Span
    other: Span | None = None


def broken_span(spans: Iterable[Span], start: date, end: date) -> Broken | None:
    """Do these periods fit a membership of ``start``..``end`` together? None, or the
    first rule that is broken and the period that breaks it: ``order`` (a period ends
    before it starts), ``overlap`` (two periods share a day; an open one shares every
    day after its start), ``outside`` (a period does not start inside the term). The
    term is the one already made longer by the periods before: only the start of a
    period must lie in it, its end may pass the entered end date, since the term moves
    with it."""
    last = end
    before: Span | None = None
    for span in sorted(spans, key=lambda s: s.start):
        if span.end is not None and span.end < span.start:
            return Broken("order", span)
        if before is not None and (before.end is None or before.end >= span.start):
            return Broken("overlap", span, before)
        if not start <= span.start <= last:
            return Broken("outside", span)
        if span.end is not None:
            last = shift(last, span.days(end))
        before = span
    return None


def check_spans(spans: Iterable[Span], start: date, end: date) -> str | None:
    """The name of the rule these periods break together (``broken_span``), or None."""
    broken = broken_span(spans, start, end)
    return broken.rule if broken is not None else None


def spans(m: Membership) -> list[Span]:
    """The freeze periods of a membership that count (not the deleted ones)."""
    return [Span(f.start_date, f.end_date) for f in m.freezes if f.deleted_at is None]


def ends_on(m: Membership, today: date) -> date:
    """The last day of the membership with its freeze periods: what every screen, the
    state and the reminders go by. ``m.end_date`` is only the date that was entered."""
    return effective_end(m.end_date, spans(m), today)


def frozen_now(m: Membership, today: date) -> Span | None:
    """The period that freezes the membership today, if any."""
    return frozen_on(spans(m), today)


def last_day(m: Membership) -> date:
    """The last day as far as it does not depend on today (``known_end``): what "which
    membership of the athlete is the current one" and the trainings count go by."""
    return known_end(m.end_date, spans(m))


def expiry_due(end: date, periods: Iterable[Span], today: date, days: int) -> date | None:
    """Is "the membership ends in ``days`` days" to be told today? The last day to
    name, or None.

    * A freeze without a last day, running or still to come: nobody knows the end, and
      the date the arithmetic gives is known to be wrong. Silent (and no repeat each
      day the end moves).
    * Every freeze has a last day: the end is certain, so it is told on its day by the
      end with the frozen days, also when that day is frozen.
    * Catching up: the latest freeze is over and fewer than ``days`` days are left, so
      the day to tell it on went by while the end was still unknown or different
      (however long ago the freeze ended: a return may be recorded late). It is told
      now; the caller sees to "once" (by the membership and the last day named), which
      also keeps it from repeating what was told on its day. A term that is over is
      never told.
    """
    periods = list(periods)
    if any(s.end is None for s in periods):
        return None
    ends = effective_end(end, periods, today)
    left = (ends - today).days
    if left == days:
        return ends
    latest = max(periods, key=lambda s: s.start, default=None)
    over = latest is not None and latest.end is not None and latest.end < today
    return ends if 0 <= left < days and over else None


def status_of(
    end: date,
    frozen: bool,
    today: date,
    left: int | None = None,
    total: int | None = None,
    start: date | None = None,
) -> Status:
    """The state of a membership; the first match wins: not begun yet, expired, used up,
    frozen, expiring, active. ``end`` is the last day with the freeze periods
    (``ends_on``), ``frozen``: a period covers today. ``left`` of ``total`` trainings are
    left; both None for a membership by time only (or when trainings are not counted in
    the club). ``start``: the first day.
    """
    if start is not None and start > today:
        return Status.UPCOMING
    if end < today:
        return Status.EXPIRED
    if left is not None and left <= 0:
        return Status.USED_UP
    if frozen:
        return Status.FROZEN
    if (end - today).days <= EXPIRING_DAYS or running_low(left, total):
        return Status.EXPIRING
    return Status.ACTIVE


def status(m: Membership, today: date, left: int | None = None) -> Status:
    periods = spans(m)
    return status_of(
        effective_end(m.end_date, periods, today),
        frozen_on(periods, today) is not None,
        today,
        left,
        m.sessions_total,
        m.start_date,
    )


def paid(m: Membership) -> Decimal:
    return sum((p.amount for p in m.payments if p.deleted_at is None), Decimal("0"))


def debt(m: Membership) -> Decimal:
    """Outstanding amount (never negative; overpayment is not debt)."""
    return max(Decimal(m.price) - paid(m), Decimal("0"))


def add_months(d: date, months: int) -> date:
    y, m = divmod(d.month - 1 + months, 12)
    year, month = d.year + y, m + 1
    if not date.min.year <= year <= date.max.year:
        return date.max if months > 0 else date.min
    return date(year, month, min(d.day, calendar.monthrange(year, month)[1]))


def period_end(start: date, months: int | None) -> date:
    """Last day of a period of ``months`` months starting on ``start``."""
    return shift(add_months(start, months or DEFAULT_MONTHS), -1)


__all__ = ["CENT", "NBSP", "fmt_money", "parse_money"]  # kept here for the module's callers
