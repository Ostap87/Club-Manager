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

``athlete.training_visits``: the single trainings athletes attended between two days (the
attendance and the private trainings answer; memberships count them against a number of
trainings). The answer is for the asking module's own arithmetic and takes no viewer: what
a person is shown of it is decided by :mod:`app.modules.athletes.training`.

``athlete.sheet_section``: label/value rows for the printable A4 athlete sheet (tournament
registration). A provider may receive the id of the tournament the sheet is printed for.

``athlete.portal_card``: what a module shows to the athlete (or a parent) about
themselves in the personal cabinet: the schedule of their groups, attendance, the
membership. The provider gets no viewer: it reads by club and athlete only and decides
itself what is fit for the athlete's eyes.

``athlete.family_links``: what else, besides the contacts of the parents, ties athletes
of one family together (the portal: the accounts of the cabinet). It serves arithmetic
only and takes no viewer: see :mod:`app.modules.athletes.family`.

``athlete.files``: the documents a module keeps for an athlete (medical certificates,
insurance policies with their scans). When the athlete is deleted for good the page
names them in the warning, the rows go with the athlete and the files are removed once
that is committed. A deletion into the trash keeps them all.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from datetime import date
from typing import TYPE_CHECKING, Any

from sqlalchemy.orm import Session

from app.core.context import ClubContext
from app.core.i18n import Translator

if TYPE_CHECKING:
    from app.modules.athletes.models import Athlete

PROFILE_SECTION = "athlete.profile_section"
TIMELINE = "athlete.timeline"
HEADER_BADGES = "athlete.header_badges"
SHEET_SECTION = "athlete.sheet_section"
PROGRESS = "athlete.progress"
FLAGS = "athlete.flags"
TRAINING_ACTION = "training.action"
DAY_TRAINING = "training.day"
TRAINING_COUNT = "athlete.training_count"
TRAINING_VISITS = "athlete.training_visits"
PORTAL_CARD = "athlete.portal_card"
ATHLETE_FILES = "athlete.files"
FAMILY_LINKS = "athlete.family_links"


@dataclass(frozen=True)
class FamilyLinkSource:
    """``links(session, club_id)`` -> ``(athlete id, key)``: athletes with the same key
    belong to one family. The keys never leave the arithmetic."""

    links: Callable[[Session, str], Sequence[tuple[str, str]]]


@dataclass(frozen=True)
class BlockStatus:
    """The status badge in the head of a profile block."""

    label: str  # translated text
    tone: str = "muted"  # success | warning | danger | accent | muted
    icon: str = ""  # icon name; empty: the default icon of the tone


@dataclass(frozen=True)
class BlockSummary:
    """What the head of a collapsed profile block tells without opening it."""

    text: str = ""  # one line of plain text
    status: BlockStatus | None = None
    pending: int = 0  # change requests waiting in this block
    attention: bool = False  # alert icon before the text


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
    # Profile tab the section belongs to: overview, training, health, sport, competitions,
    # contact, history (see PROFILE_TABS in athletes/profile_routes.py); payments is an
    # alias of training; unknown: overview.
    tab: str = "overview"
    collapsible: bool = True
    default_open: bool = True  # the context may hold block_open to override it per athlete
    # The head line of the block, built from the block's own context (no second query).
    summary: Callable[[Mapping[str, Any], Translator], BlockSummary | None] | None = None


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
    icon: str = "alert"


@dataclass(frozen=True)
class FlagProvider:
    resource: str  # read permission needed to see the flags
    # (session, ctx, ids of athletes the viewer may see, translator, the day the list is
    # about) -> {athlete id: flags}
    flags: Callable[[Session, ClubContext, list[str], Any, date], dict[str, list[AthleteFlag]]]
    # Only on the list of one training (the attendance sheet), not in other lists: a
    # warning about the trainings left on a membership means nothing in a team picker.
    training_only: bool = False
    # Only on the coach's page "Today" (/today), which is about what the coach should know
    # before the training: no certificate, a debt, a birthday.
    today_only: bool = False


@dataclass(frozen=True)
class TrainingRef:
    """One training of a day, as ``training.action`` is told about it."""

    source: str  # the roster source: "group:<id>"
    member_club_id: str
    day: date
    time: str  # "18:00"


@dataclass(frozen=True)
class TrainingAction:
    """``training.action``: a quick action of another module on the page of a training
    ("add a trial"). ``href`` gives its address, or None when it does not apply to this
    training. Shown while the module is on for the viewer and not hidden from them."""

    key: str
    label_key: str
    icon: str
    permission: str  # what the viewer must be allowed to do ("trial.create")
    href: Callable[[TrainingRef], str | None]
    order: int = 100


@dataclass(frozen=True)
class DayTraining:
    """A training of a day that is not on a group's schedule (a private one), as the
    coach's page «Сьогодні» lists it. ``athletes``: only those the viewer may see."""

    key: str
    time: str  # "18:00"
    end: str
    label_key: str  # what it is: "private training"
    href: str
    status: str  # "planned", ... : the provider's own word, for the API
    status_key: str = ""  # its label; empty: nothing to say
    tone: str = "muted"
    athletes: tuple[Athlete, ...] = ()
    others: int = 0  # taking part, but not shown to the viewer
    note: str = ""
    off: bool = False  # cancelled: shown crossed out


@dataclass(frozen=True)
class DayTrainings:
    """``training.day``: the viewer's own trainings of a day. The provider applies the
    viewer's rights and returns nothing to those who may not see them."""

    # Could the viewer have any at all, whatever the day?
    allowed: Callable[[Session, ClubContext], bool]
    find: Callable[[Session, ClubContext, date], list[DayTraining]]


@dataclass(frozen=True)
class TrainingCounter:
    resource: str  # read permission needed to learn the counts
    # (session, ctx, {athlete id: date}) -> {athlete id: trainings attended after the date}
    count: Callable[[Session, ClubContext, Mapping[str, date]], dict[str, int]]


@dataclass(frozen=True)
class TrainingVisit:
    """One training an athlete attended (was marked present at)."""

    athlete_id: str
    on: date
    training_id: str
    member_club_id: str  # whose training it was: the coach scope of the page behind href
    label: str = ""  # what the training was: the member club, the discipline, the hour
    href: str = ""  # the page of the training, for those who may read it
    # A private training: only a membership whose plan allows it is charged with it, and
    # label and href are for administrators and the coach who held it.
    private: bool = False
    coach_user_id: str = ""  # who held a private training


@dataclass(frozen=True)
class VisitSource:
    resource: str  # read permission needed to be shown single visits (not their number)
    # (session, club id, athlete ids, first day, last day) -> visits, both days included,
    # oldest first. No viewer: the caller counts with it and shows nobody the visits
    # without athletes.training.may_read_visits.
    visits: Callable[[Session, str, Sequence[str], date, date], list[TrainingVisit]]
    private: bool = False  # the source answers with private trainings only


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


@dataclass(frozen=True)
class AthleteDocuments:
    """What one module keeps for an athlete, as the warning of a deletion for good names
    it: ``count`` records (deleted ones too) and the storage ``keys`` of their files."""

    label_key: str
    count: int
    keys: tuple[str, ...] = ()


@dataclass(frozen=True)
class AthleteFiles:
    """A module's documents of an athlete, for ``athlete.files``. ``documents`` reads by
    club and athlete only, deleted records included, and returns None when there are
    none."""

    key: str
    # (session, club id, athlete id) -> what the module keeps, or None
    documents: Callable[[Session, str, str], AthleteDocuments | None]
    order: int = 100
