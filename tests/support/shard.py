"""Splits the suite into parts that CI runs side by side.

``SCM_TEST_SHARD=2/8`` keeps the second of eight parts. A file is never split, every
file lands in exactly one part, and the parts are the same on every machine: the biggest
files go first, each to the part that has the fewest tests so far.
"""

from __future__ import annotations

from collections import Counter
from collections.abc import Iterable

SHARD_ENV = "SCM_TEST_SHARD"


def parse(raw: str) -> tuple[int, int]:
    """``"2/8"`` as (2, 8); ValueError when it is not a part of a whole."""
    number, _, total = raw.partition("/")
    part, parts = int(number), int(total)
    if not 1 <= part <= parts:
        raise ValueError(raw)
    return part, parts


def assign(files: Iterable[str], parts: int) -> dict[str, int]:
    """The part (from 1) of each file; ``files`` names the file of every test."""
    load = [0] * parts
    where: dict[str, int] = {}
    for name, tests in sorted(Counter(files).items(), key=lambda pair: (-pair[1], pair[0])):
        lightest = load.index(min(load))
        load[lightest] += tests
        where[name] = lightest + 1
    return where
