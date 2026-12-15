"""Trainings counted against a membership: the pure rules (who is charged with a
training, the state of a membership, what a reminder has to tell)."""

from __future__ import annotations

from datetime import date, datetime, timedelta
from types import SimpleNamespace
from typing import Any

import pytest

from app.modules.athletes.extensions import TrainingVisit
from app.modules.membership.domain import Status, status_of
from app.modules.membership.trainings import (
    LOW,
    USED_UP,
    Counted,
    Taken,
    Usage,
    allocate,
    left_of,
    occasion,
)

D0 = date(2026, 3, 1)


def day(n: int) -> date:
    return D0 + timedelta(days=n)


def visit(n: int, training: str = "") -> TrainingVisit:
    return TrainingVisit("A", day(n), training or f"T{n}", "C")


def counted(mid: str, start: int, end: int, total: int, before: int = 0, hour: int = 0) -> Counted:
    return Counted(mid, day(start), day(end), total, before, datetime(2026, 1, 1, hour))


def days_of(taken: list[Taken]) -> list[tuple[int, bool]]:
    return [((x.visit.on - D0).days, x.over) for x in taken]


def usage(total: int, before: int = 0, within: int = 0, over: int = 0, **kw: Any) -> Usage:
    taken = [Taken(visit(i)) for i in range(within)]
    taken += [Taken(visit(within + i), over=True) for i in range(over)]
    return Usage(total, before, tuple(taken), **kw)


# ---- who is charged ------------------------------------------------------------------------


def test_marks_inside_the_term_are_charged_both_ends_included() -> None:
    got = allocate([counted("M", 0, 10, 8)], [visit(-1), visit(0), visit(5), visit(10), visit(11)])
    assert days_of(got["M"]) == [(0, False), (5, False), (10, False)]


def test_marks_beyond_the_number_are_over_the_limit_not_refused() -> None:
    got = allocate([counted("M", 0, 10, 2)], [visit(3), visit(1), visit(2)])
    assert days_of(got["M"]) == [(1, False), (2, False), (3, True)]


def test_used_before_takes_room() -> None:
    got = allocate([counted("M", 0, 10, 3, before=2)], [visit(1), visit(2)])
    assert days_of(got["M"]) == [(1, False), (2, True)]
    u = Usage(3, 2, tuple(got["M"]))
    assert (u.used, u.left, u.over) == (3, 0, 1)


def test_two_overlapping_the_one_that_ends_earlier_is_used_first() -> None:
    early = counted("early", 0, 10, 2)
    late = counted("late", 0, 20, 2)
    got = allocate([late, early], [visit(n) for n in (1, 2, 3, 4, 5, 15)])
    # Two from the one that ends first, then the next one valid that day; the fifth has
    # nobody left and is over the limit of the earliest-ending one valid on its day.
    assert days_of(got["early"]) == [(1, False), (2, False), (5, True)]
    assert days_of(got["late"]) == [(3, False), (4, False), (15, True)]


def test_ties_go_to_the_earlier_start_then_to_the_one_issued_first() -> None:
    older = counted("older", 0, 10, 1, hour=1)
    newer = counted("newer", 0, 10, 1, hour=2)
    started_first = counted("first", -5, 10, 1, hour=3)
    got = allocate([newer, older, started_first], [visit(1), visit(2), visit(3)])
    assert [(k, days_of(v)) for k, v in got.items()] == [
        ("first", [(1, False)]),
        ("older", [(2, False)]),
        ("newer", [(3, False)]),
    ]


def test_a_full_membership_does_not_block_the_next_one_only_on_days_both_cover() -> None:
    first = counted("first", 0, 5, 1)
    second = counted("second", 6, 12, 1)
    got = allocate([first, second], [visit(1), visit(2), visit(7)])
    # Day 2 is covered by the full one only: over its limit, not taken from the next.
    assert days_of(got["first"]) == [(1, False), (2, True)]
    assert days_of(got["second"]) == [(7, False)]


def test_a_day_nobody_covers_is_charged_to_nobody() -> None:
    assert allocate([counted("M", 0, 1, 5)], [visit(9)]) == {"M": []}
    assert allocate([], [visit(1)]) == {}


def test_same_marks_give_the_same_answer_whatever_their_order() -> None:
    marks = [visit(1, "b"), visit(1, "a"), visit(0)]
    once = allocate([counted("M", 0, 10, 2)], marks)
    again = allocate([counted("M", 0, 10, 2)], marks)
    assert once == again
    assert [x.visit.training_id for x in once["M"]] == ["T0", "b", "a"]  # a day keeps its order
    assert [x.over for x in once["M"]] == [False, False, True]


# ---- numbers and states --------------------------------------------------------------------


def test_usage_numbers() -> None:
    u = usage(8, before=2, within=3, over=0)
    assert (u.used, u.left, u.over, u.low, u.spent) == (5, 3, 0, False, False)
    u = usage(8, before=2, within=4)
    assert (u.left, u.low) == (2, True)
    u = usage(8, before=0, within=8, over=2)
    assert (u.used, u.left, u.over, u.low, u.spent) == (8, 0, 2, False, True)
    off = Usage(8, 3, counted=False)
    assert (off.low, off.spent, left_of(off), left_of(None), left_of(u)) == (
        False,
        False,
        None,
        None,
        0,
    )


@pytest.mark.parametrize(
    ("ends_in", "frozen", "left", "expected"),
    [
        (-1, False, 0, Status.EXPIRED),  # expired by date wins over used up
        (-1, False, None, Status.EXPIRED),
        (20, False, 0, Status.USED_UP),
        (20, True, 0, Status.USED_UP),  # used up wins over frozen
        (20, True, 1, Status.FROZEN),  # frozen wins over "few left"
        (3, True, None, Status.FROZEN),
        (-5, True, 5, Status.FROZEN),  # the flag has no dates: it stops the term, as before
        (20, False, 2, Status.EXPIRING),
        (20, False, 1, Status.EXPIRING),
        (20, False, 3, Status.ACTIVE),
        (7, False, 8, Status.EXPIRING),
        (8, False, 8, Status.ACTIVE),
        (8, False, None, Status.ACTIVE),
    ],
)
def test_state_precedence(ends_in: int, frozen: bool, left: int | None, expected: Status) -> None:
    assert status_of(D0 + timedelta(days=ends_in), frozen, D0, left) == expected


# ---- what a reminder has to tell -----------------------------------------------------------


def membership(end: int = 20, frozen: bool = False) -> Any:
    return SimpleNamespace(id="M", start_date=day(-10), end_date=day(end), frozen=frozen)


def test_low_is_one_occasion_while_trainings_are_used() -> None:
    two_left = occasion(membership(), usage(8, within=6), D0)
    one_left = occasion(membership(), usage(8, within=7), D0)
    assert two_left is not None and one_left is not None
    assert (two_left.kind, two_left.left, one_left.left) == (LOW, 2, 1)
    # The day of the sixth training both times: told once, not again when one is left.
    assert two_left.on == one_left.on == day(5)


def test_used_up_is_another_occasion_and_trainings_over_do_not_move_it() -> None:
    spent = occasion(membership(), usage(8, within=8), D0)
    over = occasion(membership(), usage(8, within=8, over=3), D0)
    assert spent is not None and over is not None
    assert (spent.kind, spent.left, spent.on) == (USED_UP, 0, day(7))
    assert over.on == spent.on


def test_occasion_with_trainings_used_before() -> None:
    found = occasion(membership(), usage(8, before=5, within=1), D0)
    assert found is not None and (found.kind, found.left, found.on) == (LOW, 2, day(0))
    # Everything was used before the count started: the first day of the membership.
    found = occasion(membership(), Usage(8, 8), D0)
    assert found is not None and (found.kind, found.on) == (USED_UP, day(-10))


@pytest.mark.parametrize(
    ("m", "u"),
    [
        (membership(), None),  # by time only
        (membership(), usage(8, within=5)),  # three left
        (membership(), Usage(8, 7, counted=False)),  # nothing is counted in the club
        (membership(frozen=True), usage(8, within=7)),
        (membership(end=-1), usage(8, within=8)),  # over by its date: told by the date
        (membership(), Usage(2)),  # a short membership nobody trained on yet
    ],
)
def test_nothing_to_tell(m: Any, u: Usage | None) -> None:
    assert occasion(m, u, D0) is None
