"""The parts of the suite that CI runs side by side leave no test out."""

from __future__ import annotations

import pytest

from tests.support import shard

FILES = ["a"] * 40 + ["b"] * 7 + ["c"] * 7 + ["d"] * 30 + ["e"]


def test_every_file_is_in_exactly_one_part() -> None:
    where = shard.assign(FILES, 3)
    assert set(where) == {"a", "b", "c", "d", "e"}
    assert set(where.values()) == {1, 2, 3}


def test_the_parts_do_not_depend_on_the_order_of_collection() -> None:
    assert shard.assign(FILES, 4) == shard.assign(reversed(FILES), 4)


def test_big_files_are_spread() -> None:
    where = shard.assign(FILES, 2)
    assert where["a"] != where["d"]


@pytest.mark.parametrize("raw", ["", "3", "0/4", "5/4", "a/b"])
def test_a_wrong_part_is_refused(raw: str) -> None:
    with pytest.raises(ValueError):
        shard.parse(raw)
