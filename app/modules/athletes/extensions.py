"""Extension points owned by the athletes module.

``athlete.profile_section``: other modules (regalia, results, attendance, documents...)
contribute a section to the one-page athlete profile without the athletes module
knowing about them.

``athlete.timeline``: modules contribute dated events (a payment, a membership, a belt, a
result...), each a plain sentence. All of them are the athlete's history, in the profile and
in the personal cabinet (:mod:`app.modules.athletes.history`); those of a provider with
``progress`` are on the development timeline of the progress too. A provider receives the
athlete and returns :class:`TimelineEntry` items built from its own records, so a deleted
record leaves no line.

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

``athlete.pauses``: the days an athlete does not have to come (a frozen membership): an
absence on such a day is not counted against them.

``athlete.expected``: since which day an athlete is expected at trainings, for many athletes
at once: since the membership began or the freeze ended, after an illness, after a word of the
family. The attendance asks before it says that somebody has stopped coming.

``athlete.sheet_section``: label/value rows for the printable A4 athlete sheet (tournament
registration). A provider may receive the id of the tournament the sheet is printed for.

``athlete.portal_card``: what a module shows to the athlete (or a parent) about
themselves in the personal cabinet: the schedule of their groups, attendance, the
membership. The provider gets no viewer: it reads by club and athlete only and decides
itself what is fit for the athlete's eyes. A card is on one of the cabinet's pages
(``section``); what of it needs the person now goes to the first page as short lines
(``brief``).

``athlete.portal_training``: the trainings ahead of an athlete, for the "next training" on
the first page of the cabinet (the groups and the private trainings answer).

``athlete.coach_contacts``, ``athlete.family_coaches``, ``athlete.program_chat``: whom a family
may call (:mod:`app.modules.athletes.coach_contacts`). The profiles answer with the contacts of
the coaches who agreed to be shown, the groups and the private trainings with the coaches
families meet now, the messages with the address of the chat.

``athlete.family_links``: what else, besides the contacts of the parents, ties athletes
of one family together (the portal: the accounts of the cabinet; the family: the relations
the club confirmed). It serves arithmetic
only and takes no viewer: see :mod:`app.modules.athletes.family`.

``athlete.family_panel``: a block (:class:`ProfileSection`) a module adds to the staff's page
«Родина» of an athlete (the membership: the discount of the family); an empty context, no block.

``athlete.files``: the documents a module keeps for an athlete (medical certificates,
insurance policies with their scans). When the athlete is deleted for good the page
names them in the warning, the rows go with the athlete and the files are removed once
that is committed. A deletion into the trash keeps them all.

``athletes.member_club``: what a module keeps about a member club, which goes with it for
good, and a call when the club is deleted or restored (:class:`MemberClubData`).

``athlete.bulk_action``: an action over many athletes at once, offered over the chosen
athletes of the list (move to a group, change the status, add a tag). The module says
what would change for whom and changes it; the confirmation, the rights, the journal, the
proposal of a coach and "all or nothing" are :mod:`app.modules.athletes.bulk`.
"""

from __future__ import annotations

from abc import ABC, abstractmethod
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import UTC, date, datetime, time
from typing import TYPE_CHECKING, Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.contact_ways import WayLink
from app.core.context import ClubContext
from app.core.db import BusinessModel
from app.core.i18n import Translator
from app.core.models import Role
from app.core.rbac.service import PermissionService

if TYPE_CHECKING:
    from app.modules.athletes.models import Athlete, MemberClub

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
PAUSES = "athlete.pauses"
EXPECTED = "athlete.expected"
PORTAL_CARD = "athlete.portal_card"
ATHLETE_FILES = "athlete.files"
BULK_ACTIONS = "athlete.bulk_action"
SELECTION_LINKS = "athlete.selection_link"
FAMILY_LINKS = "athlete.family_links"
FAMILY_PANEL = "athlete.family_panel"
MEMBER_CLUB_DATA = "athletes.member_club"


@dataclass(frozen=True)
class MemberClubData:
    """What a module keeps about a member club itself (the account it is paid to).
    ``rows(session, club)``: everything of it, deleted too; it goes for good with the club
    instead of holding it in the trash. ``switched(session, ctx, club, live)``: the club was
    deleted (``live`` False) or restored, in the transaction that did it."""

    table: str
    rows: Callable[[Session, MemberClub], Sequence[BusinessModel]]
    switched: Callable[[Session, ClubContext, MemberClub, bool], None] | None = None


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
    # None: nothing to show to this viewer, the block is left out.
    context: Callable[[Session, ClubContext, Athlete], dict[str, Any] | None]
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
    # The read permission the page behind ``href`` asks the staff for, when it is not the
    # provider's own. Without it, or with that page hidden, the entry is plain text.
    needs: str = ""


# What the history can be narrowed to (``athletes.history.kind.*``), in this order.
HISTORY_KINDS = (
    "payment",
    "membership",
    "training",
    "group",
    "competition",
    "rank",
    "document",
    "equipment",
    "shop",
    "club",
)


@dataclass(frozen=True)
class TimelineProvider:
    resource: str  # read permission the staff needs to see the entries
    # (session, ctx, athlete, translator) -> entries. The caller has checked that the viewer
    # may see the athlete. ``ctx.actor`` may be a personal cabinet (``in_cabinet``): then
    # ``href`` may lead to a page of the cabinet only. No ``href`` to a
    # record that is deleted: the entry is shown as plain text.
    entries: Callable[[Session, ClubContext, Athlete, Any], list[TimelineEntry]]
    kind: str = "club"  # one of HISTORY_KINDS
    money: bool = False  # sums: kept from a minor whose parents pay (portal/minors.py)
    progress: bool = False  # sport: on the development timeline too


def in_cabinet(ctx: ClubContext) -> bool:
    """The viewer is a personal cabinet, not the staff."""
    return ctx.actor.role == Role.ATHLETE


def day_of(ctx: ClubContext, moment: datetime) -> date:
    """Which day a stored moment was in the club."""
    aware = moment if moment.tzinfo is not None else moment.replace(tzinfo=UTC)
    return aware.astimezone(ctx.local_now().tzinfo).date()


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


# (session, ctx, ids of athletes the viewer may see, translator, the day the list is about)
# -> {athlete id: flags}
Flags = Callable[[Session, ClubContext, list[str], Any, date], dict[str, list[AthleteFlag]]]


@dataclass(frozen=True)
class FlagProvider:
    resource: str  # read permission needed to see the flags
    flags: Flags
    # Only on the list of one training (the attendance sheet), not in other lists: a
    # warning about the trainings left on a membership means nothing in a team picker.
    training_only: bool = False
    # Only on the coach's page "Today" (/today), which is about what the coach should know
    # before the training: no certificate, a debt, a birthday.
    today_only: bool = False
    # Whom of them the provider keeps from training altogether, in the same form as
    # ``flags``: the marking sheet's «the rest are present» leaves them for the coach to
    # decide, «the rest are absent» gives them a valid reason (``flags.held``).
    holds: Flags | None = None


@dataclass(frozen=True)
class TrainingRef:
    """One training of a day, as ``training.action`` is told about it."""

    source: str  # the roster source: "group:<id>"
    member_club_id: str
    day: date
    time: str  # "18:00"
    off: bool = False  # it does not take place: cancelled, or moved to another time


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

    # Does the viewer have such trainings at all, whatever the day?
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
class PauseSource:
    """``athlete.pauses``. The days are for arithmetic and take no viewer; that they are a
    pause is told only to those who may read ``resource``; the others see a valid reason."""

    resource: str
    # (session, club id, athlete id, first day, last day) -> the days of the pause between
    # them, both included
    days: Callable[[Session, str, str, date, date], set[date]]


@dataclass(frozen=True)
class Away:
    """Days, or one training, the family said beforehand the athlete would not come to."""

    first: date
    last: date
    source: str = ""  # one training alone: "group:<id>", with the hour it has now
    start: time | None = None
    # The word holds for the trainings that begin after it was said and not after it was
    # taken back (the club's time, without a zone).
    said: datetime = datetime.min
    back: datetime = datetime.max

    def covers(self, source: str | None, day: date, start: time | None) -> bool:
        """``start``: None for a sheet without an hour; it begins at the day's end."""
        if not self.first <= day <= self.last:
            return False
        if self.source and (self.source != source or (start and start != self.start)):
            return False
        begins = datetime.combine(day, start) if start else datetime.combine(day, time.max)
        return self.said < begins <= self.back

    def now(self, today: date) -> bool:
        """The word is about today and was not taken back."""
        return self.first <= today <= self.last and self.back == datetime.max


@dataclass(frozen=True)
class Viewer:
    """Whose page it is: only for what the page has read for them already. What is counted
    is the same without it."""

    ctx: ClubContext
    perms: PermissionService


@dataclass(frozen=True)
class ExpectedSource:
    """``athlete.expected``. For arithmetic, without a viewer: who is told what comes of it
    must not learn why (no word about a membership or an illness)."""

    # (session, club id, athlete ids, first day looked at, today, viewer) -> athlete id -> the first
    # day an absence says something; tomorrow for somebody who is not expected today
    since: (
        Callable[[Session, str, Sequence[str], date, date, Viewer | None], Mapping[str, date]]
        | None
    ) = None
    # Only the athletes in the answer of ``since`` are expected at all (a valid membership);
    # otherwise nothing is known against those who are not in it.
    required: bool = False
    # The same without the viewer -> the trainings that are neither missed nor visited
    away: Callable[[Session, str, Sequence[str], date, date], Mapping[str, list[Away]]] | None = (
        None
    )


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


# The pages of the personal cabinet a card may be on. The first page of the cabinet is not
# one of them: it is a short summary with links here.
PORTAL_TRAINING = "training"
PORTAL_PAYMENT = "payment"
PORTAL_DOCUMENTS = "documents"
PORTAL_RESULTS = "results"
# «Особисті дані»: the cards below the athlete's own data. Not one of the sections: the page
# is always there, with a card or without.
PORTAL_PROFILE = "profile"
PORTAL_SECTIONS = (PORTAL_TRAINING, PORTAL_PAYMENT, PORTAL_DOCUMENTS, PORTAL_RESULTS)


@dataclass(frozen=True)
class PortalBrief:
    """One line of the first page of the cabinet: something to do or worth knowing now."""

    text: str  # translated, one short sentence
    tone: str = "muted"  # danger | warning | accent | muted: also the order on the page
    # Where it leads ("/my/polls"); empty: the page of the card. The portal adds whose
    # cabinet it is.
    href: str = ""


@dataclass(frozen=True)
class PortalAction:
    """What can be done about a training of the first page: a button, or what was done."""

    label: str  # translated: "I will not come"
    href: str
    # For a screen reader, instead of ``label``: which training it is about. When ``done``,
    # the words of the link.
    hint: str = ""
    done: bool = False  # said already: ``label`` is a mark, ``href`` takes it back


# ---- whom a family may call (``athletes/coach_contacts.py``) ----------------------------

# (session, club id, user ids) -> the contacts of those who agreed to be shown to families.
COACH_CONTACTS = "athlete.coach_contacts"
# (session, club id, today) -> the ids of the coaches families would see today.
FAMILY_COACHES = "athlete.family_coaches"
# A ``ProgramChat``: where one writes to the other side in the program.
PROGRAM_CHAT = "athlete.program_chat"


@dataclass(frozen=True)
class CoachContact:
    """What a coach agreed to show families: nothing else of the profile comes here."""

    name: str
    phone: str  # E.164
    ways: Sequence[str] = ()  # in the coach's order (app/core/contact_ways.py)
    # Only for the ways the coach chose; empty otherwise.
    email: str = ""
    telegram: str = ""


@dataclass(frozen=True)
class FamilyContact:
    """A coach's contact as the cabinet draws it (``athletes/_coach_contact.html``)."""

    name: str
    phone: str
    shown: str  # the number as people read it
    ways: list[WayLink]


@dataclass(frozen=True)
class ProgramChat:
    """The chat between the staff and the cabinets, one thread an athlete."""

    # (athlete) -> the page of the cabinet
    cabinet: Callable[[Athlete], str]
    # (session, ctx, perms, athlete) -> the page of the staff; "": this person may not write
    # or nobody reads the athlete's cabinet yet.
    staff: Callable[[Session, ClubContext, PermissionService, Athlete], str]
    # The same for many athletes at once, those with a reader only: (session, ctx, perms,
    # athlete ids) -> athlete id -> (the page, who reads there: "parent", "self").
    threads: (
        Callable[
            [Session, ClubContext, PermissionService, Sequence[str]],
            Mapping[str, tuple[str, frozenset[str]]],
        ]
        | None
    ) = None


@dataclass(frozen=True)
class PortalTraining:
    """One training ahead of an athlete, as the first page of the cabinet names it."""

    day: date
    starts_at: str  # "18:00"
    ends_at: str
    title: str  # the group, or what kind of training it is
    place: str = ""
    coach: str = ""
    off: bool = False  # it does not take place then: cancelled, or moved to another time
    state: str = ""  # translated: "cancelled", "moved"...; empty: as planned
    tone: str = "muted"  # of ``state``
    note: str = ""  # translated: instead of when it is, why
    key: str = ""  # which training of a group it is (``Occurrence.key``); empty: of no group
    action: PortalAction | None = None  # filled by the portal from ``PortalCard.training``
    # The user a family may call about it: the coach of the group, not a substitute; empty:
    # nobody (it is cancelled). The portal alone turns it into ``contact``, for whom it may.
    contact_of: str = ""
    contact: FamilyContact | None = None  # filled by the portal


@dataclass(frozen=True)
class PortalCard:
    """A block of the personal cabinet. ``context`` returns what the template shows as
    ``card`` (the template also gets ``athlete``), or None when there is nothing to
    say. It must read only this athlete's rows of this club, must not rely on the
    signed-in user (an athlete has no permissions) and its template must not link to
    pages of the staff.

    A module with a page of its own in the cabinet (messages, polls) gives no template and
    no ``context``: only ``brief``, for a line that leads there."""

    key: str
    label_key: str
    template: str = ""
    # (session, club id, athlete, today) -> template data, or None for "nothing to show"
    context: Callable[[Session, str, Athlete, date], dict[str, Any] | None] | None = None
    icon: str = "info"
    order: int = 100
    # The page of the cabinet the card is on: ``PORTAL_SECTIONS`` or ``PORTAL_PROFILE``.
    section: str = PORTAL_TRAINING
    # (session, ctx, athlete, what ``context`` returned, translator) -> the lines of the
    # first page; [] when nothing is to be done. Not asked when ``context`` said None.
    # ``ctx`` is the cabinet's: for what an account has not seen yet, never for rights.
    brief: (
        Callable[[Session, ClubContext, Athlete, dict[str, Any], Translator], Sequence[PortalBrief]]
        | None
    ) = None
    # (athlete, what ``context`` returned, the next training, translator) -> the button beside
    # that training on the first page, None when there is nothing to do about it.
    training: (
        Callable[[Athlete, dict[str, Any], PortalTraining, Translator], PortalAction | None] | None
    ) = None
    # What ``context`` returned -> the user ids of the athlete's coaches of today whom a family
    # may call. The portal, which knows whose cabinet it is, answers with ``card.contacts``:
    # user id -> ``FamilyContact``, for the template and ``out``; those left out are not shown.
    coaches: Callable[[dict[str, Any]], Iterable[str | None]] | None = None
    # What ``context`` returned -> the same for the API, JSON-safe; without the staff's notes.
    out: Callable[[dict[str, Any]], dict[str, Any]] | None = None


# The trainings ahead, for the first page of the cabinet.
PORTAL_TRAININGS = "athlete.portal_training"

# (session, club id, athlete, the club's wall clock, translator) -> the trainings that are not
# over yet, in time order, the cancelled ones too. By club and athlete only, no viewer.
PortalTrainingSource = Callable[
    [Session, str, "Athlete", datetime, Translator], Sequence[PortalTraining]
]


# The code an athlete shows at the entrance, for the button of the personal cabinet.
ENTRY_CODE = "athlete.entry_code"


@dataclass(frozen=True)
class EntryCode:
    """The module that has the codes for the entrance. The portal says whose cabinet it is
    and asks for those athletes only."""

    # (session, club id, athlete, make it when there is none yet) -> the code drawn as
    # ``{"code", "svg"}``; None: this athlete has none
    code: Callable[[Session, str, Athlete, bool], dict[str, Any] | None]
    # (session, club id, athlete ids, translator) -> by athlete: the last scan as
    # ``{"at": aware datetime, "result", "tone", "message", "training", "notice"}``
    scans: Callable[[Session, str, Sequence[str], Translator], dict[str, dict[str, Any]]]


@dataclass(frozen=True)
class AthleteDocuments:
    """What one module keeps for an athlete, as the warning of a deletion for good names
    it: ``count`` records (deleted ones too) and the storage ``keys`` of their files."""

    label_key: str
    count: int
    keys: tuple[str, ...] = ()
    # Why the athlete must not be deleted for good yet (an i18n key; None: nothing holds
    # them), and what exactly it is about ("Kimono, K-01").
    refusal_key: str | None = None
    names: tuple[str, ...] = ()


@dataclass(frozen=True)
class AthleteFiles:
    """A module's documents of athletes, for ``athlete.files``. ``documents`` reads by
    club and athletes only, deleted records included, once for all of them; an athlete with
    none is left out."""

    key: str
    # (session, club id, athlete ids) -> what the module keeps, by athlete
    documents: Callable[[Session, str, Sequence[str]], Mapping[str, AthleteDocuments]]
    order: int = 100


# ---- actions over many athletes ----------------------------------------------------------


@dataclass(frozen=True)
class BulkChange:
    """What one athlete had and will have: JSON-safe values that ``BulkAction.show`` puts
    into words."""

    athlete: Athlete
    before: Any
    after: Any


@dataclass(frozen=True)
class BulkSkip:
    """An athlete the action leaves alone, and why (an i18n key)."""

    athlete: Athlete
    reason_key: str
    # The athlete already is what was asked for. Not an obstacle: a proposal that waits
    # for a decision is still applied when somebody made one of its changes meanwhile.
    settled: bool = False


@dataclass
class BulkPlan:
    changes: list[BulkChange] = field(default_factory=list)
    skips: list[BulkSkip] = field(default_factory=list)


@dataclass(frozen=True)
class SelectionLink:
    """An entry of «Дії» that takes the chosen athletes to a page of another module and
    changes nothing about them: a message to them. The button posts to ``action`` without
    the athletes; the module reads them itself (``basket.chosen_ids``), so nobody's id is
    in an address."""

    key: str
    label_key: str
    action: str  # the address of a POST route of the module
    permission: str
    icon: str = "arrow-right"
    order: int = 100
    # A POST route that does the same for one person: it reads the field ``athletes`` of
    # the form. The window of an athlete's contacts offers it; empty: only for a choice.
    one: str = ""
    # Also for those who may only propose: the page behind sends a request for approval.
    proposes: bool = False


class BulkAction(ABC):
    """One entry of «Дії» over the chosen athletes."""

    key: str  # part of the address: "status"
    label_key: str
    icon: str = "pencil"
    # Who may do it: "write" does it, "propose" sends one request about all the athletes.
    permission: str
    order: int = 100
    # The fields of the form (``values``: what was sent, ``errors``: field -> key, ``ctx``:
    # the answer of ``context``).
    template: str

    def context(self, session: Session, ctx: ClubContext) -> dict[str, Any]:
        """What the form needs: the groups to choose from."""
        return {}

    @abstractmethod
    def clean(self, session: Session, ctx: ClubContext, raw: Mapping[str, Any]) -> dict[str, Any]:
        """JSON-safe parameters from a form or an API body; ``ValidationFailed`` with field
        errors. Also called with its own result when a proposal is approved."""

    @abstractmethod
    def target(
        self, session: Session, ctx: ClubContext, params: Mapping[str, Any], t: Translator
    ) -> str:
        """The aim of the action in words: the name of the group."""

    @abstractmethod
    def plan(
        self,
        session: Session,
        ctx: ClubContext,
        athletes: Sequence[Athlete],
        params: Mapping[str, Any],
    ) -> BulkPlan:
        """Who changes how and who is left alone. Changes nothing; every athlete is in one
        of the two lists."""

    @abstractmethod
    def apply(
        self, session: Session, ctx: ClubContext, plan: BulkPlan, params: Mapping[str, Any]
    ) -> None:
        """Make the changes of the plan, inside the caller's savepoint and
        ``audit_batch``, with exactly one journal entry per athlete, before and after.
        Any exception undoes everything. Never commits."""

    def show(self, session: Session, ctx: ClubContext, value: Any, t: Translator) -> str:
        """``BulkChange.before`` or ``after`` in words."""
        return str(value) if value else "\u2014"


def named_once(session: Session, model: Any, club_id: str, ids: Sequence[str]) -> dict[str, str]:
    """id -> name of the club's groups or tags for ``BulkAction.show``, deleted ones too.
    ``show`` is asked for every athlete: each name is read once per request."""
    cache: dict[tuple[str, str, str], str | None] = session.info.setdefault("bulk.names", {})
    keys = {i: (model.__tablename__, club_id, i) for i in ids}
    unknown = [i for i, key in keys.items() if key not in cache]
    if unknown:
        rows = session.execute(
            select(model.id, model.name).where(model.club_id == club_id, model.id.in_(unknown))
        )
        cache.update(dict.fromkeys((keys[i] for i in unknown), None))
        cache.update({keys[i]: name for i, name in rows})
    return {i: name for i, key in keys.items() if (name := cache[key]) is not None}
