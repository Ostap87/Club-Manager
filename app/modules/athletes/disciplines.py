"""Disciplines and their variants (e.g. «Grappling Gi» is a variant of «Grappling»).

Stub of the foundation task: nothing has a parent yet, so both helpers return what they get.
Task D adds ``Discipline.parent_id`` and fills them in.
"""

from __future__ import annotations

from collections.abc import Iterable, Sequence
from typing import TYPE_CHECKING

from sqlalchemy.orm import Session

from app.core.context import ClubContext

if TYPE_CHECKING:
    from app.modules.athletes.models import Discipline


def expand_ids(session: Session, ctx: ClubContext, ids: Sequence[str]) -> list[str]:
    """The chosen discipline ids together with the ids of their variants (list filter)."""
    return list(ids)


def codes_with_parents(disciplines: Iterable[Discipline]) -> set[str]:
    """The codes of the disciplines together with the codes of their parents (federations)."""
    return {d.code for d in disciplines}
