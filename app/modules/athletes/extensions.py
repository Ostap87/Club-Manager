"""Extension points owned by the athletes module.

``athlete.profile_section``: other modules (regalia, results, attendance, documents...)
contribute a section to the one-page athlete profile without the athletes module
knowing about them.

``athlete.timeline``: modules contribute dated events (belts, results, weigh-ins...) to
the development timeline on the profile. A provider receives the athlete and returns
:class:`TimelineEntry` items.

``athlete.header_badges``: belts, ranks etc. shown under the name in the profile header.

``athlete.progress``: blocks of the athlete progress history (ranks, achievements...) shown
on the profile and in the progress dialog. The athletes module adds the weight block and
the timeline itself.

``athlete.flags``: short warnings next to an athlete's name in lists other modules show
(the attendance sheet, the team picker and roster), for example an injury. A provider
receives many athlete ids at once.

``athlete.training_count``: how many trainings athletes attended since a date of their
own (the attendance module answers; grading readiness asks).

``athlete.sheet_section``: label/value rows for the printable A4 athlete sheet (tournament
registration). A provider may receive the id of the tournament the sheet is printed for.

``athlete.portal_card``: what a module shows to the athlete (or a parent) about
themselves in the personal cabinet: the schedule of their groups, attendance, the
membership. The provider gets no viewer: it reads by club and athlete only and decides
itself what is fit for the athlete's eyes.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from dataclasses import dataclass
from datetime import date
from typing import TYPE_CHECKING, Any

from sqlalchemy.orm import Session

from app.core.context import ClubContext

if TYPE_CHECKING:
    from app.modules.athletes.models import Athlete

PROFILE_SECTION = "athlete.profile_section"
TIMELINE = "athlete.timeline"
HEADER_BADGES = "athlete.header_badges"
SHEET_SECTION = "athlete.sheet_section"
PROGRESS = "athlete.progress"
FLAGS = "athlete.flags"
TRAINING_COUNT = "athlete.training_count"
PORTAL_CARD = "athlete.portal_card"


@dataclass(frozen=True)
class ProfileSection:
    key: str
    label_key: str
    template: str
    context: Callable[[Session, ClubContext, Athlete], dict[str, Any]]
    resource: str  # read permission needed to see the section
    icon: str = "info"
    order: int = 100
    wide: bool = False  # span the full content width
    # Profile tab the section belongs to: overview, sport, health, payments, contact,
    # history (see PROFILE_TABS in the athletes router); unknown: overview.
    tab: str = "overview"


@dataclass(frozen=True)
class TimelineEntry:
    on: date
    kind: str  # e.g. "belt", "result", "weight"
    title: str
    subtitle: str = ""
    icon: str = "info"
    color: str = "muted"  # CSS colour token: emerald, amber, blue...
    href: str | None = None


@dataclass(frozen=True)
class TimelineProvider:
    resource: str  # read permission needed to contribute
    # (session, ctx, athlete, translator) -> entries
    entries: Callable[[Session, ClubContext, Athlete, Any], list[TimelineEntry]]


@dataclass(frozen=True)
class HeaderBadge:
    """A small item in the profile header (belt, sport rank...)."""

    label: str
    color: str = "slate"
    kind: str = "chip"  # chip | belt
    stripes: int = 0
    title: str = ""


@dataclass(frozen=True)
class HeaderBadgeProvider:
    resource: str
    badges: Callable[[Session, ClubContext, Athlete], list[HeaderBadge]]


@dataclass(frozen=True)
class AthleteFlag:
    """A short warning shown next to the athlete's name in lists."""

    label: str
    color: str = "amber"
    title: str = ""


@dataclass(frozen=True)
class FlagProvider:
    resource: str  # read permission needed to see the flags
    # (session, ctx, ids of athletes the viewer may see, translator, the day the list is
    # about) -> {athlete id: flags}
    flags: Callable[[Session, ClubContext, list[str], Any, date], dict[str, list[AthleteFlag]]]


@dataclass(frozen=True)
class TrainingCounter:
    resource: str  # read permission needed to learn the counts
    # (session, ctx, {athlete id: date}) -> {athlete id: trainings attended after the date}
    count: Callable[[Session, ClubContext, Mapping[str, date]], dict[str, int]]


@dataclass(frozen=True)
class SheetRow:
    label: str
    value: str
    wide: bool = False  # span both columns of the sheet grid


@dataclass(frozen=True)
class SheetSection:
    """A titled block of rows on the printable athlete sheet."""

    key: str
    label_key: str
    resource: str  # read permission needed to print the block
    # (session, ctx, athlete, translator, tournament_id or None) -> rows; [] hides the block
    rows: Callable[[Session, ClubContext, Athlete, Any, str | None], list[SheetRow]]
    order: int = 100


@dataclass(frozen=True)
class ProgressBlock:
    """A collapsible block of the athlete progress history.

    ``context`` returns the template context; ``empty: True`` in it makes the block show
    its ``empty_key`` message instead of the template.
    """

    key: str
    label_key: str
    template: str
    empty_key: str
    resource: str  # read permission needed to see the block
    context: Callable[[Session, ClubContext, Athlete], dict[str, Any]]
    icon: str = "info"
    order: int = 100


@dataclass(frozen=True)
class PortalCard:
    """A block of the personal cabinet. ``context`` returns what the template shows as
    ``card`` (the template also gets ``athlete``), or None when there is nothing to
    say. It must read only this athlete's rows of this club, must not rely on the
    signed-in user (an athlete has no permissions) and its template must not link to
    pages of the staff."""

    key: str
    label_key: str
    template: str
    # (session, club id, athlete, today) -> template data, or None for "nothing to show"
    context: Callable[[Session, str, Athlete, date], dict[str, Any] | None]
    icon: str = "info"
    order: int = 100
