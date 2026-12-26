"""Extension point owned by the attendance module.

``attendance.roster_source``: another module gives the marking sheet its own list of
athletes, for example the members of a training group. A source has a key; the sheet is
asked for it as ``?source=<key>:<value>`` and the session remembers it, so a reopened
session shows the same people. A source may also name the trainings of a day
(``trainings``): the marking page offers them as one-tap shortcuts, which is how the
sheet is opened from a phone. A scan of an athlete's QR code at an entrance device reads
the same trainings to find the one the athlete came to (``app.modules.attendance.qr``):
the sheet a training links to names its roster and its start, and ``Training.end`` says
when it is over. A training that does not take place (cancelled, or moved to another
date) stays in the list with ``Training.closed``, crossed out; ``RosterSource.closed``
refuses the marks and the scans for it.

``attendance.scan_notice``: a module that knows a reason to send a scanned athlete to
the coach (the membership ran out) says so. The device then shows one neutral line and
nothing about the reason; the mark is written all the same. A contribution is a
``ScanNotice`` or a plain function with the signature of ``ScanNotice.check``: a module
that does not depend on attendance (membership) contributes the function under the
string key and imports nothing of this module.

``attendance.absence_notice``: who has said beforehand that they will not come to a
training, and why. The marking sheets show it by the name; nobody is marked by it.

``attendance.tab``: a page of another module that stands among the tabs of «Відвідуваність»
(«Сьогодні» of the module today). Without it the attendance pages work by themselves.
"""

from __future__ import annotations

from collections.abc import Callable, Collection, Sequence
from dataclasses import dataclass
from datetime import date
from typing import NamedTuple

from sqlalchemy import Select
from sqlalchemy.orm import Session

from app.core.context import ClubContext

ROSTER_SOURCE = "attendance.roster_source"
SCAN_NOTICE = "attendance.scan_notice"
ABSENCE_NOTICE = "attendance.absence_notice"
TAB = "attendance.tab"


@dataclass(frozen=True)
class Roster:
    label: str  # shown above the sheet ("Діти 7-10")
    member_club_id: str
    discipline_id: str | None
    athlete_ids: Sequence[str]
    back_href: str | None = None  # where the sheet was opened from
    color: str = "slate"  # chip colour of the label


@dataclass(frozen=True)
class Closed:
    """Why a training of the schedule cannot be marked on its planned day."""

    moved: bool = False  # it takes place at another time; False: cancelled
    reason: str = ""  # for the staff and the cabinets, never for the entrance device
    # Where a moved training went.
    day: date | None = None
    time: str = ""  # "19:00"


@dataclass(frozen=True)
class Training:
    """A training of the day the viewer may mark or look at."""

    label: str  # the name of the group
    # The marking sheet, or the recorded session for those who only read; empty: a
    # training nobody has marked yet, for those who only read.
    href: str
    time: str = ""  # "17:00"
    note: str = ""  # the member club, the place
    color: str = "slate"
    total: int = 0  # athletes on the list
    present: int | None = None  # None: not marked yet
    own: bool = False  # the viewer leads it: listed first
    # "19:30": when the training is over. A QR scan counts for a training from half an
    # hour before its start until its end; a source that does not say is taken as
    # ``app.modules.attendance.qr.DEFAULT_LENGTH`` long.
    end: str = ""
    # "group:<id>": whose training it is, for the page "Today".
    source: str = ""
    closed: Closed | None = None  # it does not take place: crossed out, no sheet


@dataclass(frozen=True)
class SourceName:
    """What a source calls one of its values: a training group in the journal."""

    value: str  # "<id>" in "group:<id>"
    label: str
    own: bool = False  # the viewer leads it


class Spell(NamedTuple):
    """An athlete is on the lists of a source from ``joined`` until the day before ``left``."""

    athlete_id: str
    source: str  # "group:<id>"
    joined: date
    left: date | None = None  # None: still is
    name: str = ""  # of the source, for those who may see it


@dataclass(frozen=True)
class RosterSource:
    key: str  # "group" in "group:<id>"
    # (session, ctx, value, day of the training) -> the roster the viewer may use on
    # that day, or None
    resolve: Callable[[Session, ClubContext, str, date], Roster | None]
    # (session, ctx, day) -> the trainings of that day, in the order of the day
    trainings: Callable[[Session, ClubContext, date], list[Training]] | None = None
    # What the viewer must be allowed to read for ``trainings`` to answer at all.
    resource: str = ""
    # (session, ctx, value, day, start as "HH:MM" or "") -> why the training of that day
    # and hour cannot be marked, or None
    closed: Callable[[Session, ClubContext, str, date, str], Closed | None] | None = None
    # (session, ctx, value, day, start as "HH:MM" or "") -> the account of the one who
    # leads the training of that day and hour (the substitute instead of the coach), or
    # None. No viewer: a rule of the schedule
    leader: Callable[[Session, ClubContext, str, date, str], str | None] | None = None
    # (session, ctx) -> everything of this source the viewer may see, the switched-off too:
    # the journal names its trainings by it and is filtered by it
    names: Callable[[Session, ClubContext], list[SourceName]] | None = None
    # For arithmetic, without a viewer. (session, club id, a statement of athlete ids, first
    # day, today, the sources asked about or None) -> when these athletes were on its lists
    # between the two days
    spells: (
        Callable[
            [Session, str, Select[tuple[str]], date, date, Collection[str] | None], list[Spell]
        ]
        | None
    ) = None
    # The same without the last -> how many of them were on each list on some day, and the
    # most lists one of them was on
    sizes: (
        Callable[[Session, str, Select[tuple[str]], date, date], tuple[dict[str, int], int]] | None
    ) = None


@dataclass(frozen=True)
class ScanNotice:
    """``attendance.scan_notice``: asked when an athlete's QR code is scanned, before the
    mark is written. No viewer: the entrance device is nobody's account, so the check
    reads by club and athlete only. True: the device adds "see the coach" to its
    answer, without saying why."""

    # (session, club id, athlete id, day of the training) -> the athlete should see the coach
    check: Callable[[Session, str, str, date], bool]


@dataclass(frozen=True)
class AbsenceNotice:
    """``attendance.absence_notice``: the athletes (or their parents) who have said they
    will not come to one training. The caller has checked the right to the sheet."""

    # (session, club id, source "group:<id>", day, start as "HH:MM", athlete ids)
    # -> the reason in words by athlete id; an athlete who said nothing is absent
    reasons: Callable[[Session, str, str, date, str, Sequence[str]], dict[str, str]]


@dataclass(frozen=True)
class AttendanceTab:
    """``attendance.tab``: shown while the module is on for the viewer and its menu entry
    is not hidden from them. The first tab is the one «Відвідуваність» in the menu opens."""

    key: str
    label_key: str
    href: str
    order: int = 10  # the module's own tabs: another day 50, the journal 60
    # (session, ctx) -> could the viewer ever have something on it?
    when: Callable[[Session, ClubContext], bool] | None = None
    # (session, ctx, source, day, start as "HH:MM") -> the tab's own address of the
    # marking sheet of this training, or None. A link to the sheet then leads there.
    sheet: Callable[[Session, ClubContext, str, date, str], str | None] | None = None
