"""Trainings counted against a membership: the pure rules (who is charged with a
training, the state of a membership, what a reminder has to tell)."""

from __future__ import annotations

from dataclasses import replace
from datetime import date, datetime, timedelta
from types import SimpleNamespace
from typing import Any

import pytest

from app.modules.athletes.extensions import TrainingVisit
from app.modules.membership.domain import Status, status_of
from app.modules.membership.trainings import (
    FRESH_DAYS,
    LOW,
    USED_UP,
    Counted,
    Taken,
    Usage,
    allocate,
    left_of,
    occasion,
    overlapping,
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
    # nobody left and is over the limit of the latest-ending one valid on its day (the
    # current one, after a renewal).
    assert days_of(got["early"]) == [(1, False), (2, False)]
    assert days_of(got["late"]) == [(3, False), (4, False), (5, True), (15, True)]


def test_over_the_limit_goes_to_the_latest_ending_of_those_valid_that_day() -> None:
    a, b, c = counted("a", 0, 5, 1), counted("b", 0, 10, 1), counted("c", 8, 20, 1)
    got = allocate([c, a, b], [visit(n) for n in (1, 2, 3, 9, 10, 12)])
    assert days_of(got["a"]) == [(1, False)]
    assert days_of(got["b"]) == [(2, False), (3, True)]  # day 3: a and b are valid, b ends later
    assert days_of(got["c"]) == [(9, False), (10, True), (12, True)]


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
    assert overlapping([first, second], {"second"}) == [second]  # they share nothing
    assert days_of(got["first"]) == [(1, False), (2, True)]
    assert days_of(got["second"]) == [(7, False)]


def test_a_day_nobody_covers_is_charged_to_nobody() -> None:
    assert allocate([counted("M", 0, 1, 5)], [visit(9)]) == {"M": []}
    assert allocate([], [visit(1)]) == {}


def test_only_a_chain_of_overlaps_can_share_trainings() -> None:
    old = counted("old", -1100, -1070, 8)
    before = counted("before", -40, -5, 8)
    bridge = counted("bridge", -10, 3, 8)
    now = counted("now", 0, 30, 8)
    later = counted("later", 31, 60, 8)
    pool = [old, before, bridge, now, later]
    # "before" touches "now" only through "bridge"; a day apart is not an overlap.
    assert {m.id for m in overlapping(pool, {"now"})} == {"now", "bridge", "before"}
    assert overlapping(pool, {"old"}) == [old]
    assert overlapping(pool, set()) == [] and overlapping([], {"now"}) == []
    # Leaving the others out changes nothing for the ones asked about.
    marks = [visit(n) for n in (-1090, -20, -8, -7, 1, 2, 3, 40)]
    part = allocate(overlapping(pool, {"now"}), marks)
    whole = allocate(pool, marks)
    assert all(part[k] == whole[k] for k in ("now", "bridge", "before"))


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
    # A pass for one or two trainings is not running low before somebody trains on it.
    assert [usage(t).low for t in (1, 2, 3)] == [False, False, False]
    assert usage(2, within=1).low and usage(2, before=1).low and usage(3, within=1).low
    off = Usage(8, 3, counted=False)
    assert (off.low, off.spent, left_of(off), left_of(None), left_of(u)) == (
        False,
        False,
        None,
        None,
        0,
    )


@pytest.mark.parametrize(
    ("ends_in", "frozen", "left", "total", "expected"),
    [
        (-1, False, 0, 8, Status.EXPIRED),  # expired by date wins over used up
        (-1, False, None, None, Status.EXPIRED),
        (20, False, 0, 8, Status.USED_UP),
        (20, True, 0, 8, Status.USED_UP),  # used up wins over frozen
        (20, True, 1, 8, Status.FROZEN),  # frozen wins over "few left"
        (3, True, None, None, Status.FROZEN),
        (-5, True, 5, 8, Status.EXPIRED),  # a freeze does not hide that the term is over
        (20, False, 2, 8, Status.EXPIRING),
        (20, False, 1, 8, Status.EXPIRING),
        (20, False, 3, 8, Status.ACTIVE),
        (20, False, 2, 2, Status.ACTIVE),  # a fresh pass for two trainings is not running out
        (20, False, 1, 1, Status.ACTIVE),
        (20, False, 1, 2, Status.EXPIRING),  # once somebody trained on it, it is
        (7, False, 8, 8, Status.EXPIRING),
        (8, False, 8, 8, Status.ACTIVE),
        (8, False, None, None, Status.ACTIVE),
    ],
)
def test_state_precedence(
    ends_in: int, frozen: bool, left: int | None, total: int | None, expected: Status
) -> None:
    assert status_of(D0 + timedelta(days=ends_in), frozen, D0, left, total) == expected


# ---- what a reminder has to tell -----------------------------------------------------------


def membership(end: int = 20, frozen: bool = False) -> Any:
    """A membership as ``occasion`` reads it; ``frozen``: an open freeze since day -5."""
    period = SimpleNamespace(start_date=day(-5), end_date=None, deleted_at=None)
    return SimpleNamespace(
        id="M", start_date=day(-10), end_date=day(end), freezes=[period] if frozen else []
    )


TOLD = day(6)  # the day the reminders look: trainings are on days 0..7 at most


def test_low_is_one_occasion_while_trainings_are_used() -> None:
    two_left = occasion(membership(), usage(8, within=6), TOLD)
    one_left = occasion(membership(), usage(8, within=7), TOLD)
    assert two_left is not None and one_left is not None
    assert (two_left.kind, two_left.left, one_left.left) == (LOW, 2, 1)
    # One occasion: told when two are left and not again when one is left.
    assert two_left.key == one_left.key == "low_8"
    assert two_left.on == one_left.on == day(5)  # the day of the sixth training


def test_used_up_is_another_occasion_and_trainings_over_do_not_move_it() -> None:
    spent = occasion(membership(), usage(8, within=8), day(8))
    over = occasion(membership(), usage(8, within=8, over=3), day(8))
    assert spent is not None and over is not None
    assert (spent.kind, spent.left, spent.on) == (USED_UP, 0, day(7))
    assert over.key == spent.key == "used_up_8" != "low_8"


def test_the_key_has_no_day_a_late_sheet_could_move_but_the_number_re_arms_it() -> None:
    told = occasion(membership(), usage(4, within=4), day(4))
    # A forgotten earlier sheet is saved: the day the last training was used moves.
    late = Usage(4, 0, tuple(Taken(visit(n), over=n > 2) for n in (-1, 0, 1, 2, 3)))
    again = occasion(membership(), late, day(4))
    assert told is not None and again is not None
    assert told.on != again.on and told.key == again.key
    raised = occasion(membership(), usage(6, within=4), day(4))
    assert raised is not None and raised.key == "low_6"


def test_only_fresh_news_is_told() -> None:
    low = usage(8, within=6)  # the sixth training was on day 5
    assert occasion(membership(), low, day(5 + FRESH_DAYS)) is not None
    assert occasion(membership(), low, day(5 + FRESH_DAYS + 1)) is None
    spent = usage(8, within=8)
    assert occasion(membership(), spent, day(7 + FRESH_DAYS + 1)) is None


def test_occasion_with_trainings_used_before() -> None:
    found = occasion(membership(), usage(8, before=5, within=1), D0)
    assert found is not None and (found.kind, found.left, found.on) == (LOW, 2, day(0))
    # "Used before" had done it already: the first training charged is the news, so a
    # pass for two trainings first used a week after it was issued is still told.
    found = occasion(membership(), usage(2, within=1), day(1))
    assert found is not None and (found.kind, found.left, found.on) == (LOW, 1, day(0))
    found = occasion(membership(), usage(8, before=7, within=1), day(1))
    assert found is not None and (found.kind, found.on) == (USED_UP, day(0))
    # Nothing charged at all: the first day of the membership, if that is still fresh.
    start = day(-10)
    found = occasion(membership(), Usage(8, 8), start)
    assert found is not None and (found.kind, found.on) == (USED_UP, start)
    assert occasion(membership(), Usage(8, 8), D0) is None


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


def test_used_up_is_told_while_a_freeze_runs_and_running_low_is_not() -> None:
    """Only what the state shows as "frozen" is held back: used up comes before it."""
    frozen = membership(frozen=True)
    spent = occasion(frozen, usage(8, within=8), day(8))
    assert spent is not None and (spent.kind, spent.key) == (USED_UP, "used_up_8")
    assert occasion(frozen, usage(8, within=7), day(7)) is None


def test_trainings_a_freeze_gave_back_can_be_used_up_again() -> None:
    def frozen(first: int, last: int) -> Any:
        m = membership()
        m.freezes = [SimpleNamespace(start_date=day(first), end_date=day(last), deleted_at=None)]
        return m

    told = occasion(membership(), usage(2, within=2), day(1))  # used up on days 0 and 1
    assert told is not None and told.key == "used_up_2"
    # A freeze entered afterwards for days 0-1 gave both trainings back; they are used
    # up again on days 5 and 6: another occasion, told again.
    used_again = Usage(2, 0, (Taken(visit(5)), Taken(visit(6))))
    again = occasion(frozen(0, 1), used_again, day(6))
    assert again is not None and again.key == "used_up_2_2" != told.key
    # The same when it runs low again.
    low = occasion(frozen(0, 1), Usage(3, 0, (Taken(visit(5)),)), day(5))
    assert low is not None and low.key == "low_3_2"
    # A freeze after the day it was used up gives nothing back: not told a second time.
    same = occasion(frozen(3, 9), usage(2, within=2), day(2))
    assert same is not None and same.key == told.key


# ---- private trainings ---------------------------------------------------------------------


def test_a_private_training_is_charged_only_where_the_plan_counts_it() -> None:
    private = TrainingVisit("A", day(3), "P3", "", private=True)
    group_only = counted("G", 0, 10, 8)
    both = replace(counted("B", 0, 20, 8), private=True)
    got = allocate([group_only, both], [visit(2), private])
    # The group training is taken from the membership that ends first, the private one
    # passes it by.
    assert days_of(got["G"]) == [(2, False)] and days_of(got["B"]) == [(3, False)]
    assert allocate([group_only], [private]) == {"G": []}


@pytest.mark.parametrize("private_first", [True, False])
def test_of_two_that_end_together_group_trainings_spare_the_private_one(
    private_first: bool,
) -> None:
    group = counted("G", 0, 20, 12, hour=1)
    both = replace(counted("B", 0, 20, 4, hour=0 if private_first else 2), private=True)
    own = [TrainingVisit("A", day(n), f"P{n}", "", private=True) for n in (10, 11, 12)]
    got = allocate([both, group], [*(visit(n) for n in range(1, 6)), *own])
    assert len(got["G"]) == 5 and days_of(got["B"]) == [(10, False), (11, False), (12, False)]


def test_a_private_training_beyond_the_number_is_over_the_limit() -> None:
    both = replace(counted("B", 0, 20, 1), private=True)
    private = TrainingVisit("A", day(3), "P3", "", private=True)
    assert days_of(allocate([both], [visit(2), private])["B"]) == [(2, False), (3, True)]
