"""Extension point owned by the attendance module.

``attendance.roster_source``: another module gives the marking sheet its own list of
athletes, for example the members of a training group. A source has a key; the sheet is
asked for it as ``?source=<key>:<value>`` and the session remembers it, so a reopened
session shows the same people.
"""

from __future__ import annotations

from collections.abc import Callable, Sequence
from dataclasses import dataclass
from datetime import date

from sqlalchemy.orm import Session

from app.core.context import ClubContext

ROSTER_SOURCE = "attendance.roster_source"


@dataclass(frozen=True)
class Roster:
    label: str  # shown above the sheet ("Діти 7-10")
    member_club_id: str
    discipline_id: str | None
    athlete_ids: Sequence[str]
    back_href: str | None = None  # where the sheet was opened from
    color: str = "slate"  # chip colour of the label


@dataclass(frozen=True)
class RosterSource:
    key: str  # "group" in "group:<id>"
    # (session, ctx, value, day of the training) -> the roster the viewer may use on
    # that day, or None
    resolve: Callable[[Session, ClubContext, str, date], Roster | None]
