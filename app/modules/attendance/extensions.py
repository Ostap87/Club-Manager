"""Extension point owned by the attendance module.

``attendance.roster_source``: another module gives the marking sheet its own list of
athletes, for example the members of a training group. A source has a key; the sheet is
asked for it as ``?source=<key>:<value>`` and the session remembers it, so a reopened
session shows the same people. A source may also name the trainings of a day
(``trainings``): the marking page offers them as one-tap shortcuts, which is how the
sheet is opened from a phone.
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
class Training:
    """A training of the day the viewer may mark or look at."""

    label: str  # the name of the group
    href: str  # the marking sheet, or the recorded session for those who only read
    time: str = ""  # "17:00"
    note: str = ""  # the member club, the place
    color: str = "slate"
    total: int = 0  # athletes on the list
    present: int | None = None  # None: not marked yet
    own: bool = False  # the viewer leads it: listed first


@dataclass(frozen=True)
class RosterSource:
    key: str  # "group" in "group:<id>"
    # (session, ctx, value, day of the training) -> the roster the viewer may use on
    # that day, or None
    resolve: Callable[[Session, ClubContext, str, date], Roster | None]
    # (session, ctx, day) -> the trainings of that day, in the order of the day
    trainings: Callable[[Session, ClubContext, date], list[Training]] | None = None
