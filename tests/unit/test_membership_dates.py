"""Dates of the membership module: one range for what is typed, and arithmetic that a
row from before the range was checked cannot overflow."""

from __future__ import annotations

from datetime import date

from app.modules.membership.domain import (
    Span,
    add_months,
    broken_span,
    effective_end,
    in_range,
    known_end,
    period_end,
    shift,
)

LAST = date(9999, 12, 31)


def test_the_range_is_the_one_of_the_private_trainings() -> None:
    assert in_range(date(2000, 1, 1)) and in_range(date(2100, 12, 31))
    assert not in_range(date(1999, 12, 31)) and not in_range(date(2101, 1, 1))
    assert not in_range(date(1, 1, 1)) and not in_range(date(2206, 5, 1))


def test_shift_stays_at_the_edge_of_what_a_date_can_be() -> None:
    assert shift(date(2026, 1, 31), 1) == date(2026, 2, 1)
    assert shift(LAST, 5) == LAST and shift(date.min, -5) == date.min


def test_a_term_for_ever_with_freezes_does_not_overflow() -> None:
    today = date(2026, 12, 24)
    open_freeze = [Span(date(2026, 12, 1))]
    assert effective_end(LAST, open_freeze, today) == LAST
    assert known_end(LAST, [Span(date(2026, 1, 1), date(2026, 1, 10))]) == LAST
    assert known_end(date(2026, 1, 31), [Span(date(2026, 1, 1), LAST)]) == LAST
    spans = [Span(date(2026, 1, 1), date(2026, 1, 10)), Span(date(2026, 3, 1), date(2026, 3, 5))]
    assert broken_span(spans, date(2025, 1, 1), LAST) is None


def test_months_past_the_last_year_stay_at_the_edge() -> None:
    assert add_months(date(9999, 12, 15), 1) == LAST
    assert period_end(date(9999, 12, 15), 1) == date(9999, 12, 30)
    assert add_months(date(1, 1, 15), -1) == date.min
    assert period_end(date(2026, 1, 31), 1) == date(2026, 2, 27)
