"""Freeze periods of a membership: the pure rules. The end date they give, which periods
fit a membership together, the state, and which days are charged with a training."""

from __future__ import annotations

from datetime import date, datetime, timedelta
from types import SimpleNamespace
from typing import Any

import pytest

from app.modules.athletes.extensions import TrainingVisit
from app.modules.membership.domain import (
    Span,
    Status,
    broken_span,
    check_spans,
    effective_end,
    ends_on,
    expiry_due,
    frozen_days,
    frozen_now,
    frozen_on,
    known_end,
    last_day,
    status,
)
from app.modules.membership.service import current_by_athlete
from app.modules.membership.trainings import Counted, allocate


def d(day: int, month: int = 3) -> date:
    return date(2026, month, day)


START, END = d(1), d(20)  # the membership of the design: 01.03 - 20.03.2026


# ---- the end date -----------------------------------------------------------------------------


def test_a_period_with_an_end_makes_the_term_longer_by_its_days() -> None:
    freeze = Span(d(5), d(18))  # 14 days, both ends frozen
    assert freeze.days(d(10)) == 14
    assert effective_end(END, [freeze], d(10)) == d(3, 4)
    # Whatever day it is: before it starts (a planned freeze), while it runs, after it.
    assert {effective_end(END, [freeze], day) for day in (d(1), d(5), d(18), d(19), d(30, 4))} == {
        d(3, 4)
    }
    assert Span(d(5), d(5)).days(d(5)) == 1  # one day is a day


def test_an_open_period_moves_the_end_by_one_day_each_day() -> None:
    freeze = Span(d(5))
    assert [freeze.days(day) for day in (d(1), d(5), d(6), d(10))] == [0, 0, 1, 5]
    assert [effective_end(END, [freeze], day) for day in (d(5), d(6), d(10))] == [
        d(20),
        d(21),
        d(25),
    ]
    # Long after the entered end date the membership is still valid: it never expires
    # while it is frozen.
    assert effective_end(END, [freeze], d(1, 6)) >= d(1, 6)


def test_ending_a_freeze_leaves_the_end_date_where_it_is() -> None:
    """Ended on the 10th: the 9th is the last frozen day and the 10th counts again."""
    today = d(10)
    still_open = effective_end(END, [Span(d(5))], today)
    ended = effective_end(END, [Span(d(5), today - timedelta(days=1))], today)
    assert still_open == ended == d(25)
    assert frozen_on([Span(d(5), d(9))], today) is None and frozen_on([Span(d(5))], today)


def test_several_periods_add_up_and_none_is_counted_twice() -> None:
    periods = [Span(d(3), d(4)), Span(d(8), d(10)), Span(d(21))]  # 2 + 3 + open
    assert frozen_days(periods, d(25)) == 2 + 3 + 4
    assert effective_end(END, periods, d(25)) == d(29)
    assert known_end(END, periods) == d(25)  # the periods with an end only
    # The same list again gives the same answer: nothing is stored to drift.
    assert effective_end(END, periods, d(25)) == d(29)
    assert effective_end(END, [], d(25)) == END


def test_a_period_may_end_after_the_entered_end_date() -> None:
    freeze = Span(d(19), d(28))  # starts inside the term, ends eight days after it
    assert check_spans([freeze], START, END) is None
    assert effective_end(END, [freeze], d(19)) == d(30)
    # The day after the freeze the membership has the two days it had left.
    assert frozen_on([freeze], d(29)) is None


# ---- which periods fit together -----------------------------------------------------------------


@pytest.mark.parametrize(
    ("periods", "broken"),
    [
        ([], None),
        ([Span(d(5), d(18))], None),
        ([Span(START)], None),  # from the first day
        ([Span(END)], None),  # from the last day
        ([Span(d(5), d(4))], "order"),
        ([Span(d(5), d(8)), Span(d(8), d(9))], "overlap"),  # they share the 8th
        ([Span(d(5), d(8)), Span(d(9), d(9))], None),  # the next day is free
        ([Span(d(9), d(12)), Span(d(5), d(8))], None),  # the order they are given in is free
        ([Span(d(5)), Span(d(15), d(16))], "overlap"),  # an open one takes every later day
        ([Span(d(3), d(4)), Span(d(10))], None),  # an open one may come last
        ([Span(d(10)), Span(d(12))], "overlap"),  # two open ones
        ([Span(d(28, 2), d(5))], "outside"),  # starts before the membership
        ([Span(d(21), d(22))], "outside"),  # starts after its last day
        # The term is already longer by the earlier period: the 25th is inside it.
        ([Span(d(5), d(18)), Span(d(25), d(26))], None),
        ([Span(d(5), d(18)), Span(d(4, 4), d(5, 4))], "outside"),  # the day after 03.04
        ([Span(d(5), d(18)), Span(d(3, 4))], None),  # on its new last day
    ],
)
def test_which_periods_fit_a_membership(periods: list[Span], broken: str | None) -> None:
    assert check_spans(periods, START, END) == broken


def test_the_period_that_does_not_fit_is_named() -> None:
    first, later = Span(d(15), d(10, 4)), Span(d(12, 4), d(14, 4))
    assert broken_span([later, first], START, END) is None  # the 12.04 is inside: until 16.04
    # The earlier one ended on the 17th, or taken away: the later one is left outside.
    for rest in ([Span(d(15), d(17)), later], [later]):
        found = broken_span(rest, START, END)
        assert found is not None and (found.rule, found.span, found.other) == (
            "outside",
            later,
            None,
        )
    # Two that share a day: the later one of them, and the one it runs into.
    mine = Span(d(10), d(12))
    found = broken_span([Span(d(12), d(14)), mine], START, END)
    assert found is not None and (found.rule, found.span.start, found.other) == (
        "overlap",
        d(12),
        mine,
    )


# ---- which membership is the current one -------------------------------------------------------


def test_an_open_freeze_does_not_make_an_old_membership_the_current_one() -> None:
    def issued(mid: str, start: date, end: date, *periods: Span) -> Any:
        m = membership(*periods)
        m.id, m.athlete_id, m.deleted_at, m.start_date, m.end_date = mid, "A", None, start, end
        return m

    old = issued("old", START, END, Span(d(5)))  # frozen since the 5th, never ended
    new = issued("new", d(21), d(20, 4))
    # By the arithmetic of the open freeze the old one ends after the new one from 06.04.
    assert ends_on(old, d(6, 4)) > ends_on(new, d(6, 4))
    assert last_day(old) == END and last_day(new) == d(20, 4)
    assert current_by_athlete([old, new], d(6, 4)) == {"A": new}
    assert current_by_athlete([new, old], d(6, 4)) == {"A": new}
    # A freeze with a last day does make it longer: its end does not move by itself.
    closed = issued("closed", START, END, Span(d(5), d(18)))  # ends on 03.04
    short = issued("short", d(21), d(31))
    assert current_by_athlete([short, closed], d(25)) == {"A": closed}


# ---- when "it ends in N days" is told ----------------------------------------------------------


def test_expiring_is_told_on_its_day_by_the_end_with_the_freeze() -> None:
    assert expiry_due(END, [], d(17), 3) == END
    assert [expiry_due(END, [], day, 3) for day in (d(16), d(18), d(20), d(21))] == [None] * 4
    # A freeze with a last day: the end is certain. 12.03 + 8 days = 20.03, and the day
    # to tell it on is frozen.
    holidays = [Span(d(11), d(18))]
    assert frozen_on(holidays, d(17)) is not None
    assert expiry_due(d(12), holidays, d(17), 3) == d(20)
    assert expiry_due(d(12), holidays, d(13), 7) == d(20)
    assert expiry_due(d(12), holidays, d(16), 3) is None
    assert expiry_due(d(12), holidays, d(18), 3) is None  # still frozen: its day was the 17th


def test_expiring_is_silent_while_a_freeze_has_no_last_day() -> None:
    opened = [Span(d(18))]
    # Three days are left on each of these days by the arithmetic: nothing, not daily.
    for day in (d(18), d(19), d(25), d(9, 4), d(1, 6)):
        assert effective_end(END, opened, day) - day <= timedelta(days=3)
        assert expiry_due(END, opened, day, 3) is None, day
    # A planned one too: the 20th is already known to be the wrong date.
    assert frozen_on(opened, d(17)) is None and effective_end(END, opened, d(17)) == END
    assert expiry_due(END, opened, d(17), 3) is None
    assert expiry_due(END, [Span(d(15))], d(13), 7) is None
    assert expiry_due(END, [Span(d(3), d(4)), Span(d(15))], d(15), 7) is None  # after a past one


def test_expiring_is_told_once_a_freeze_has_ended_with_fewer_days_left() -> None:
    ended = [Span(d(18), d(9, 4))]  # ended on 10.04: 23 days, the last day is 12.04
    assert effective_end(END, ended, d(10, 4)) == d(12, 4)
    # The day to tell it on (09.04) was frozen without a last day then. Told now; the
    # caller keeps it to once per membership and last day.
    assert [expiry_due(END, ended, day, 3) for day in (d(10, 4), d(11, 4), d(12, 4))] == [
        d(12, 4)
    ] * 3
    assert expiry_due(END, ended, d(13, 4), 3) is None  # over
    # Enough days are left: it waits for its day like any other.
    assert expiry_due(END, ended, d(10, 4), 1) is None
    assert expiry_due(END, ended, d(11, 4), 1) == d(12, 4)
    # However long ago the freeze ended: a return of 06.04 recorded on the 10th (the
    # last frozen day is 05.04). A term until 25.03 ends on 13.04, in three days.
    late = [Span(d(18), d(5, 4))]
    assert expiry_due(d(25), late, d(10, 4), 7) == d(13, 4)
    assert expiry_due(d(25), late, d(13, 4), 7) == d(13, 4)  # its last day
    # A term that is over is never told, whenever its freeze got its last day.
    assert expiry_due(d(25), late, d(14, 4), 7) is None
    assert expiry_due(END, [Span(d(18), d(20))], d(10, 4), 7) is None  # over since 23.03
    # While the latest freeze is not over there is nothing to catch up with: its day was
    # or will be told by the end that is certain.
    assert expiry_due(d(12), [Span(d(1), d(2)), Span(d(13), d(18))], d(16), 7) is None
    assert expiry_due(d(12), [Span(d(1), d(2)), Span(d(13), d(18))], d(19), 7) == d(20)


# ---- the state --------------------------------------------------------------------------------


def membership(*periods: Span, total: int | None = None, deleted: tuple[Span, ...] = ()) -> Any:
    rows = [SimpleNamespace(start_date=s.start, end_date=s.end, deleted_at=None) for s in periods]
    rows += [SimpleNamespace(start_date=s.start, end_date=s.end, deleted_at=d(1)) for s in deleted]
    return SimpleNamespace(start_date=START, end_date=END, freezes=rows, sessions_total=total)


CASES = [
    # (periods, trainings (left, total), today) -> state; the first match wins.
    ((), None, d(21), Status.EXPIRED),
    ((), None, d(20), Status.EXPIRING),  # its last day
    ((), None, d(13), Status.EXPIRING),  # seven days to go
    ((), None, d(12), Status.ACTIVE),
    # The end is the one with the frozen days: 03.04.
    ((Span(d(5), d(18)),), None, d(21), Status.ACTIVE),
    ((Span(d(5), d(18)),), None, d(27), Status.EXPIRING),
    ((Span(d(5), d(18)),), None, d(3, 4), Status.EXPIRING),
    ((Span(d(5), d(18)),), None, d(4, 4), Status.EXPIRED),
    # Frozen: a period covers today, on its first and on its last day too.
    ((Span(d(5), d(18)),), None, d(4), Status.ACTIVE),
    ((Span(d(5), d(18)),), None, d(5), Status.FROZEN),
    ((Span(d(5), d(18)),), None, d(18), Status.FROZEN),
    ((Span(d(5), d(18)),), None, d(19), Status.ACTIVE),
    ((Span(d(5)),), None, d(1, 6), Status.FROZEN),  # open: frozen, never expired
    ((Span(d(15)),), None, d(10), Status.ACTIVE),  # a planned freeze is not one yet
    # Frozen wins over "expiring": by the date and by the trainings.
    ((Span(d(14), d(25)),), None, d(25), Status.FROZEN),  # ends 01.04, a week from the 25th
    ((Span(d(5), d(18)),), (1, 8), d(10), Status.FROZEN),
    # Used up wins over frozen; expired wins over used up.
    ((Span(d(5), d(18)),), (0, 8), d(10), Status.USED_UP),
    ((Span(d(5), d(18)),), (0, 8), d(4, 4), Status.EXPIRED),
    ((), (0, 8), d(10), Status.USED_UP),
    ((), (2, 8), d(10), Status.EXPIRING),
    ((), (3, 8), d(10), Status.ACTIVE),
]


@pytest.mark.parametrize(("periods", "trainings", "today", "expected"), CASES)
def test_state_precedence(
    periods: tuple[Span, ...], trainings: tuple[int, int] | None, today: date, expected: Status
) -> None:
    left, total = trainings or (None, None)
    assert status(membership(*periods, total=total), today, left) == expected


def test_a_deleted_period_does_nothing() -> None:
    m = membership(deleted=(Span(d(5), d(18)),))
    assert ends_on(m, d(10)) == END and frozen_now(m, d(10)) is None
    assert status(m, d(10)) == Status.ACTIVE
    m = membership(Span(d(5), d(6)), deleted=(Span(d(8)),))
    assert ends_on(m, d(15)) == d(22)


# ---- which days are charged ---------------------------------------------------------------------


def visit(day: date, training: str = "") -> TrainingVisit:
    return TrainingVisit("A", day, training or day.isoformat(), "C")


def counted(mid: str, end: date, total: int, *frozen: Span, start: date = START) -> Counted:
    return Counted(mid, start, known_end(end, frozen), total, 0, datetime(2026, 1, 1), frozen)


def days_of(taken: list[Any]) -> list[tuple[int, int, bool]]:
    return [(x.visit.on.day, x.visit.on.month, x.over) for x in taken]


def test_a_frozen_day_is_not_charged_and_the_longer_term_is() -> None:
    m = counted("M", END, 8, Span(d(5), d(18)))
    assert m.end == d(3, 4)
    marks = [d(4), d(5), d(10), d(18), d(19), d(25), d(3, 4), d(4, 4)]
    got = allocate([m], [visit(x) for x in marks])
    # Not the 5th, the 10th or the 18th (frozen); the days after the entered end date
    # up to 03.04 are days of the membership; 04.04 is after it.
    assert days_of(got["M"]) == [(4, 3, False), (19, 3, False), (25, 3, False), (3, 4, False)]


def test_a_visit_on_a_frozen_day_is_not_over_the_limit_either() -> None:
    m = counted("M", END, 2, Span(d(10), d(12)))
    got = allocate([m], [visit(x) for x in (d(2), d(3), d(11), d(13))])
    # Used up on the 3rd; the 11th is frozen: charged to nobody; the 13th is over.
    assert days_of(got["M"]) == [(2, 3, False), (3, 3, False), (13, 3, True)]


def test_an_open_period_freezes_every_day_from_its_first_one() -> None:
    m = counted("M", END, 8, Span(d(10)))
    assert m.end == END  # no known last day beyond the entered one
    got = allocate([m], [visit(x) for x in (d(9), d(10), d(15), d(30))])
    assert days_of(got["M"]) == [(9, 3, False)]


def test_a_frozen_day_goes_to_another_membership_that_is_valid() -> None:
    frozen = counted("frozen", END, 8, Span(d(5), d(18)))
    other = counted("other", d(31), 8, start=d(10))
    got = allocate([frozen, other], [visit(x) for x in (d(4), d(6), d(12), d(25))])
    # The 6th: nobody (one frozen, the other not started). The 12th: the other one.
    # The 25th: both are valid, "other" (ends 31.03) before "frozen" (ends 03.04).
    assert days_of(got["frozen"]) == [(4, 3, False)]
    assert days_of(got["other"]) == [(12, 3, False), (25, 3, False)]


def test_which_ends_earlier_goes_by_the_end_with_the_known_frozen_days() -> None:
    a = counted("a", END, 1, Span(d(5), d(18)))  # ends 03.04 with its freeze
    b = counted("b", d(25), 1)
    got = allocate([a, b], [visit(d(2)), visit(d(3)), visit(d(4))])
    # "b" ends earlier (25.03 < 03.04): it is used first, and the excess goes to "a".
    assert days_of(got["b"]) == [(2, 3, False)]
    assert days_of(got["a"]) == [(3, 3, False), (4, 3, True)]


def test_ending_an_open_freeze_can_change_which_membership_is_charged_first() -> None:
    """The example of the manual (the chapter about trainings): while a freeze has no
    last day the count goes by the dates known so far, and it is recounted after."""
    marks = [visit(d(6)), visit(d(7))]
    second = counted("second", d(25), 8, start=d(5))
    running = counted("first", END, 8, Span(d(15)))  # frozen from the 15th, not ended
    got = allocate([running, second], marks)
    assert (len(got["first"]), len(got["second"])) == (2, 0)  # the first ends earlier
    ended = counted("first", END, 8, Span(d(15), d(21)))  # ended on the 22nd: seven days
    assert ended.end == d(27)  # later than the second one now
    got = allocate([ended, second], marks)
    assert (len(got["first"]), len(got["second"])) == (0, 2)
