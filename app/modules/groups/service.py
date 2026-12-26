"""Training groups and the weekly schedule: visibility, validation and the week view.

Visibility: an administrator sees every group; a coach sees the groups of the member
clubs they are assigned to. Writing needs the "write" level of ``training.group``; there
is nothing to propose here. Nothing is deleted: an athlete leaves a group, a slot ends,
a group is switched off. A group may have a limit of places and a waiting list
(``app/modules/groups/waitlist.py``).
"""

from __future__ import annotations

from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import date, time, timedelta
from typing import Any
from urllib.parse import urlencode

from sqlalchemy import Select, false, func, or_, select
from sqlalchemy.orm import Session

from app.core.audit.service import record
from app.core.config import get_settings
from app.core.context import ClubContext
from app.core.errors import ValidationFailed
from app.core.i18n import get_translator
from app.core.models import LEADING_CLUB_ROLES, ClubRole, User, UserClub
from app.core.modules.registry import ModuleAccess, registry
from app.core.rbac.admin_rights import kept_hidden, visible_users
from app.core.rbac.permissions import Decision, Role
from app.core.rbac.service import PermissionDenied, PermissionService
from app.core.tenancy import NotFound, TenantRepository
from app.core.ui import blocked_path
from app.modules.athletes.models import (
    Athlete,
    AthleteStatus,
    Discipline,
    MemberClub,
    member_club_coach,
)
from app.modules.athletes.queries import scoped, search
from app.modules.athletes.service import DISCIPLINE_COLORS, DisciplineService, MemberClubService
from app.modules.attendance.extensions import Closed, Roster, SourceName, Training
from app.modules.attendance.models import AttendanceSession
from app.modules.attendance.service import ATTENDANCE, counts_by_session, took_place
from app.modules.groups import sessions, waitlist
from app.modules.groups.models import (
    TrainingGroup,
    TrainingGroupMember,
    TrainingSessionChange,
    TrainingSlot,
    WaitlistEntry,
)
from app.modules.groups.sessions import Occurrence
from app.modules.groups.waitlist import Places

GROUP = "training.group"
SOURCE_KEY = "group"  # "group:<id>" names a group's roster on the attendance sheet
WEEKDAYS = (1, 2, 3, 4, 5, 6, 7)
COLORS = DISCIPLINE_COLORS
PROFILES = "profiles"  # optional: a phone in the user's profile makes him reachable
NAME_MAX, PLACE_MAX, NOTE_MAX = 120, 120, 2000
CANDIDATES = 50  # offered at once in "add to the group"; the search finds the others
FIRST_YEAR, LAST_YEAR = 2000, 2100
# "" clears them
OPTIONAL = (
    "discipline_id",
    "coach_user_id",
    "note",
    "capacity",
    "responsible_user_id",
)
# A training lasts this long when its slot is given no end: the form puts the end this
# far after the start (the coach changes it), and so does the server for an empty one.
DEFAULT_LENGTH = 90  # minutes


class _GroupRepo(TenantRepository[TrainingGroup]):
    model = TrainingGroup


class _MemberRepo(TenantRepository[TrainingGroupMember]):
    model = TrainingGroupMember


class _SlotRepo(TenantRepository[TrainingSlot]):
    model = TrainingSlot


class _WaitRepo(TenantRepository[WaitlistEntry]):
    model = WaitlistEntry


def source_of(group_id: str) -> str:
    return f"{SOURCE_KEY}:{group_id}"


def parse_hhmm(raw: Any) -> str | None:
    """ "18:00" (also "18:00:00" or "9:30") as "HH:MM"; None when it is not a time."""
    text = str(raw or "").strip()
    if len(text) == 4 and text[1] == ":":
        text = "0" + text
    if len(text) < 5:
        return None
    try:
        return time.fromisoformat(text).strftime("%H:%M")
    except ValueError:
        return None


def default_end(start: str) -> str:
    """The end of a training that starts at ``start`` ("HH:MM") and lasts
    ``DEFAULT_LENGTH``, no later than 23:59 of the same day."""
    hour, minute = (int(part) for part in start.split(":"))
    last = min(hour * 60 + minute + DEFAULT_LENGTH, 23 * 60 + 59)
    return f"{last // 60:02d}:{last % 60:02d}"


def monday_of(day: date) -> date:
    return day - timedelta(days=day.isoweekday() - 1)


def in_range(day: date) -> bool:
    """A week the schedule can show: far ends of the calendar are not real weeks (and
    date arithmetic overflows there)."""
    return FIRST_YEAR <= day.year <= LAST_YEAR


def week_or_today(day: date | None, today: date) -> date:
    """The Monday of the asked week; today's week when the date is missing or absurd."""
    return monday_of(day if day is not None and in_range(day) else today)


def sheet_href(group_id: str, day: date, starts_at: str) -> str:
    query = urlencode({"source": source_of(group_id), "date": day.isoformat(), "time": starts_at})
    return f"/attendance?{query}"


@dataclass(frozen=True)
class Contacts:
    """How to reach a person: shown to the club's staff on a group page only."""

    email: str = ""
    phone: str = ""


@dataclass(frozen=True)
class AttendanceAccess:
    read: bool = False  # may see who was marked
    mark: bool = False  # may open the marking sheet (write or propose)


@dataclass(frozen=True)
class Cell:
    """One training on one day of the week view."""

    training: Occurrence
    group: TrainingGroup
    members: int
    session_id: str | None = None
    present: int | None = None
    href: str | None = None  # the marking sheet or the recorded session
    own: bool = False  # the viewer leads it (``GroupService.leads``)

    @property
    def slot(self) -> TrainingSlot:
        """The weekly slot it comes from; the day, the hours and the place of this very
        training are the cell's own (it may be moved)."""
        return self.training.slot

    @property
    def day(self) -> date:
        return self.training.day

    @property
    def starts_at(self) -> str:
        return self.training.starts_at

    @property
    def ends_at(self) -> str:
        return self.training.ends_at

    @property
    def place(self) -> str | None:
        return self.training.place

    @property
    def state(self) -> str:
        return self.training.state

    @property
    def struck(self) -> bool:
        return self.training.struck

    @property
    def change(self) -> TrainingSessionChange | None:
        return self.training.change


@dataclass
class Day:
    day: date
    cells: list[Cell] = field(default_factory=list)


@dataclass(frozen=True)
class Waiting:
    """One athlete in the queue of a group."""

    position: int
    entry: WaitlistEntry
    athlete: Athlete


def slot_summary(slots: Iterable[TrainingSlot]) -> list[tuple[tuple[int, ...], str, str]]:
    """Slots as "Mon, Wed, Fri 18:00-19:30": (weekdays, start, end), earliest day first."""
    by_time: dict[tuple[str, str], list[int]] = {}
    for s in slots:
        by_time.setdefault((s.starts_at, s.ends_at), []).append(s.weekday)
    rows = [(tuple(sorted(set(days))), start, end) for (start, end), days in by_time.items()]
    return sorted(rows, key=lambda r: (r[0][0], r[1]))


def responsible_key(user_id: str) -> str:
    """The key of a responsible person in ``GroupService.coach_names``."""
    return "responsible:" + user_id


class GroupService:
    def __init__(self, session: Session, ctx: ClubContext, perms: PermissionService) -> None:
        self.session = session
        self.ctx = ctx
        self.perms = perms
        self.repo = _GroupRepo(session, ctx)
        self.member_repo = _MemberRepo(session, ctx)
        self.slot_repo = _SlotRepo(session, ctx)
        self.wait_repo = _WaitRepo(session, ctx)

    # ---- reference data -----------------------------------------------------------------

    def clubs(self) -> Sequence[MemberClub]:
        return MemberClubService(self.session, self.ctx).visible()

    def disciplines(self) -> Sequence[Discipline]:
        return DisciplineService(self.session, self.ctx).list(active_only=True)

    def _members(self) -> Any:
        """Accounts of the club, of any role (staff and personal cabinets), switched on."""
        return (
            select(User)
            .join(UserClub, UserClub.user_id == User.id)
            .where(
                UserClub.club_id == self.ctx.club_id,
                User.is_active.is_(True),
                User.deleted_at.is_(None),
            )
            .order_by(User.display_name)
        )

    def _staff(self) -> Any:
        """Coaches and administrators of the club: whoever may lead a group."""
        return self._members().where(UserClub.role.in_((Role.COACH.value, Role.ADMIN.value)))

    def coaches(self) -> list[User]:
        """Whom the viewer may pick as the coach of a group: the super-administrator is
        nobody else's to pick (``visible_users``); he picks everyone, himself included."""
        stmt = self._staff().where(
            visible_users(self.ctx.actor), UserClub.club_role.in_(LEADING_CLUB_ROLES)
        )
        return list(self.session.scalars(stmt))

    def responsibles(self) -> list[User]:
        """Whom the viewer may name as the responsible person of a group without a coach:
        any account registered in the club (staff, an athlete's or a parent's cabinet),
        under the same rule of the super-administrator as the coaches. Only those in
        ``reachable`` may be chosen."""
        return list(self.session.scalars(self._members().where(visible_users(self.ctx.actor))))

    def reachable(self, users: Iterable[User]) -> set[str]:
        """The ids of these accounts that have contact details: an e-mail on the account,
        a phone in the user's profile ("Мій профіль", while the profiles module is on), or
        the phone of the athlete an athlete's own cabinet belongs to."""
        users = list(users)
        found = {u.id for u in users if (u.email or "").strip()}
        rest = {u.id for u in users} - found
        if rest:
            # The athlete's own cabinet: the phone of that athlete record.
            found |= set(
                self.session.scalars(
                    select(UserClub.user_id)
                    .join(Athlete, Athlete.id == UserClub.athlete_id)
                    .where(
                        UserClub.club_id == self.ctx.club_id,
                        UserClub.user_id.in_(rest),
                        UserClub.club_role == ClubRole.ATHLETE.value,
                        Athlete.club_id == self.ctx.club_id,
                        Athlete.deleted_at.is_(None),
                        Athlete.phone.is_not(None),
                        Athlete.phone != "",
                    )
                )
            )
            rest -= found
        if (
            rest
            and PROFILES in registry
            and ModuleAccess(self.session, self.ctx.club_id).is_enabled(PROFILES)
        ):
            # A guarded import: groups does not depend on profiles (as notifications).
            from app.modules.profiles.models import UserProfile

            found |= set(
                self.session.scalars(
                    select(UserProfile.user_id).where(
                        UserProfile.user_id.in_(rest),
                        UserProfile.deleted_at.is_(None),
                        UserProfile.phone.is_not(None),
                        UserProfile.phone != "",
                    )
                )
            )
        return found

    def responsible_person(self, group: TrainingGroup) -> User | None:
        """The group's responsible person to name on the group page; ``None`` for a viewer
        who may not see him (the super-administrator, ``kept_hidden``): neither his name
        nor his contacts are shown to them."""
        user_id = group.responsible_user_id
        if not user_id or kept_hidden(self.session, self.ctx.actor, [user_id]):
            return None
        return self.session.scalars(self._members().where(User.id == user_id)).first()  # type: ignore[no-any-return]

    def sees_contacts(self) -> bool:
        """The responsible person's contacts are for the club's staff (administrators and
        coaches), never for a personal cabinet (owner's decision of 19.12.2026); and only
        for whoever may read contacts: the person at the reception may not. The *coach* of
        the group is another matter: since 23.12.2026 the families of the group's own
        athletes see the coach's number, when the coach agreed (``groups/portal.py``)."""
        return self.ctx.actor.role in (Role.ADMIN, Role.COACH) and self.perms.can(
            "athlete.contacts.read"
        )

    def sees_people(self) -> bool:
        """Who is in a group and who waits for a place: for whoever may read the athletes
        or the attendance, or changes the groups. The schedule alone (the person at the
        reception) shows the trainings, not the people."""
        return any(
            self.perms.can(right)
            for right in ("athlete.core.read", f"{ATTENDANCE}.read", f"{GROUP}.update")
        )

    def contacts(self, user: User) -> Contacts:
        """How to reach this account, from the same sources as ``reachable``: the e-mail on
        the account; the phone in the user's profile (while the profiles module is on),
        else the phone of the athlete an athlete's own cabinet belongs to."""
        phone = ""
        if PROFILES in registry and ModuleAccess(self.session, self.ctx.club_id).is_enabled(
            PROFILES
        ):
            from app.modules.profiles.models import UserProfile

            phone = (
                self.session.scalar(
                    select(UserProfile.phone).where(
                        UserProfile.user_id == user.id, UserProfile.deleted_at.is_(None)
                    )
                )
                or ""
            ).strip()
        if not phone:
            phone = (
                self.session.scalar(
                    select(Athlete.phone)
                    .join(UserClub, UserClub.athlete_id == Athlete.id)
                    .where(
                        UserClub.club_id == self.ctx.club_id,
                        UserClub.user_id == user.id,
                        UserClub.club_role == ClubRole.ATHLETE.value,
                        Athlete.club_id == self.ctx.club_id,
                        Athlete.deleted_at.is_(None),
                    )
                )
                or ""
            ).strip()
        return Contacts(email=(user.email or "").strip(), phone=phone)

    def coach_names(self, groups: Iterable[TrainingGroup]) -> dict[str, User]:
        """The coaches and the responsible persons of these groups, to name them on a
        page: shown as a fact, not offered in a picker. Coaches are keyed by id and named
        whoever they are (the super-administrator too); responsible persons are keyed by
        ``responsible_key(id)`` and only those the viewer may see (``visible_users``):
        the same account coaching one listed group never names him as the hidden
        responsible person of another (owner's decision of 19.12.2026)."""
        groups = list(groups)
        coach_ids = {g.coach_user_id for g in groups if g.coach_user_id}
        other_ids = {g.responsible_user_id for g in groups if g.responsible_user_id}
        found: dict[str, User] = {}
        if coach_ids:
            found.update(
                (u.id, u) for u in self.session.scalars(self._staff().where(User.id.in_(coach_ids)))
            )
        if other_ids:
            found.update(
                (responsible_key(u.id), u)
                for u in self.session.scalars(
                    self._members().where(User.id.in_(other_ids), visible_users(self.ctx.actor))
                )
            )
        return found

    def discipline_choices(self, group: TrainingGroup | None) -> list[Discipline]:
        """Active disciplines plus the group's own one when it was switched off."""
        items = list(self.disciplines())
        if group is not None and group.discipline_id not in {d.id for d in items}:
            own = self.session.get(Discipline, group.discipline_id or "")
            if own is not None and own.club_id == self.ctx.club_id:
                items.append(own)
        return items

    def hidden_coach(
        self, group: TrainingGroup | None, field: str = "coach_user_id"
    ) -> User | None:
        """The group's coach (or responsible person, ``field="responsible_user_id"``) when
        the viewer may not see him (the super-administrator): the form does not offer
        him, and saving it keeps him (``kept_hidden``)."""
        user_id = getattr(group, field) if group is not None else None
        if not user_id:
            return None
        if not kept_hidden(self.session, self.ctx.actor, [user_id]):
            return None
        return self.session.get(User, user_id)

    def _with_own(self, items: list[User], group: TrainingGroup | None, field: str) -> list[User]:
        """The choices plus the group's own one when that account is switched off (unless
        the viewer may not see him: see ``hidden_coach``)."""
        own_id = getattr(group, field) if group is not None else None
        if own_id and own_id not in {u.id for u in items} and not self.hidden_coach(group, field):
            own = self.session.get(User, own_id)
            if own is not None:
                items.append(own)
        return items

    def substitutes(self, group: TrainingGroup) -> list[User]:
        """Whom the viewer may name to lead one training instead of the group's coach:
        staff who already work with the group's member club (its coaches, and
        administrators). Somebody without the club would see neither the training nor
        its athletes, and a substitution never widens anybody's access."""
        assigned = select(member_club_coach.c.user_id).where(
            member_club_coach.c.member_club_id == group.member_club_id
        )
        stmt = self._staff().where(
            visible_users(self.ctx.actor),
            UserClub.club_role.in_(LEADING_CLUB_ROLES),
            or_(UserClub.role == Role.ADMIN.value, User.id.in_(assigned)),
        )
        return [u for u in self.session.scalars(stmt) if u.id != group.coach_user_id]

    def people(self, user_ids: Iterable[str | None]) -> dict[str, User]:
        """The substitutes to name next to a training, by id: a fact, as the coach of a
        group (``coach_names``)."""
        ids = {i for i in user_ids if i}
        if not ids:
            return {}
        stmt = self._staff().where(User.id.in_(ids))
        return {u.id: u for u in self.session.scalars(stmt)}

    def coach_choices(self, group: TrainingGroup | None) -> list[User]:
        """Who may lead a group, plus its own coach (see ``_with_own``)."""
        return self._with_own(self.coaches(), group, "coach_user_id")

    def responsible_choices(self, group: TrainingGroup | None) -> list[User]:
        """Who may answer for a group, plus its own responsible person (``_with_own``)."""
        return self._with_own(self.responsibles(), group, "responsible_user_id")

    def can_write(self) -> bool:
        return self.perms.can(f"{GROUP}.update")

    def attendance_access(self) -> AttendanceAccess:
        """What the viewer may do with attendance: the schedule links to the marking
        sheet only for those who can use it."""
        actor = self.ctx.actor
        enabled = ModuleAccess(self.session, self.ctx.club_id).is_enabled("attendance", actor.role)
        if not enabled or blocked_path(self.session, actor, "/attendance"):
            return AttendanceAccess()
        return AttendanceAccess(
            read=self.perms.can(f"{ATTENDANCE}.read"),
            mark=self.perms.decision(f"{ATTENDANCE}.create") != Decision.DENY,
        )

    # ---- groups -------------------------------------------------------------------------

    def groups(
        self, *, member_club_id: str = "", mine: bool = False, include_inactive: bool = False
    ) -> list[TrainingGroup]:
        club_ids = [c.id for c in self.clubs()]
        if member_club_id:
            club_ids = [c for c in club_ids if c == member_club_id]
        if not club_ids:
            return []
        stmt = self.repo.query().where(TrainingGroup.member_club_id.in_(club_ids))
        if not include_inactive:
            stmt = stmt.where(TrainingGroup.is_active.is_(True))
        if mine:
            stmt = stmt.where(self.is_mine())
        return list(self.repo.list(stmt.order_by(TrainingGroup.name)))

    def labels(self, groups: Iterable[TrainingGroup]) -> dict[str, str]:
        """The groups to choose from, by id: groups of two member clubs may have one name,
        then the club stands beside it."""
        groups = list(groups)
        names = [g.name.casefold() for g in groups]
        clubs = {c.id: c.label for c in self.clubs()}
        return {
            g.id: g.name
            if names.count(name) == 1
            else f"{g.name} ({clubs.get(g.member_club_id, '')})"
            for g, name in zip(groups, names, strict=True)
        }

    def is_mine(self) -> Any:
        """The viewer's own groups (the "only my groups" filter): those he coaches and
        those he is the responsible person of (owner's decision of 19.12.2026). Who leads
        a group (``coach_user_id``) keeps its own meaning elsewhere."""
        me = self.ctx.actor.user_id
        if not me:
            return false()
        return or_(TrainingGroup.coach_user_id == me, TrainingGroup.responsible_user_id == me)

    def owns(self, group: TrainingGroup) -> bool:
        """``is_mine`` for one loaded group."""
        me = self.ctx.actor.user_id
        return bool(me) and me in (group.coach_user_id, group.responsible_user_id)

    def leads_any(self) -> bool:
        """Does the viewer have own groups (coached or answered for)? Then "today" is
        about them."""
        if not self.ctx.actor.user_id:
            return False
        return bool(self.groups(mine=True))

    def get(self, group_id: str) -> TrainingGroup:
        group = self.repo.get(group_id)
        if group.member_club_id not in {c.id for c in self.clubs()}:
            raise NotFound(f"TrainingGroup {group_id}")
        return group

    def _clean(self, raw: Mapping[str, Any], existing: TrainingGroup | None) -> dict[str, Any]:
        errors: dict[str, str] = {}

        def value(key: str, default: Any = None) -> Any:
            """What is sent; a key left out keeps the current value."""
            if key in raw and (raw[key] is not None or key in OPTIONAL):
                return raw[key]
            return getattr(existing, key) if existing is not None else default

        name = " ".join(str(value("name") or "").split())
        if not name:
            errors["name"] = "groups.error.name"
        elif len(name) > NAME_MAX:
            errors["name"] = "groups.error.name_long"
        club_id = str(value("member_club_id") or "")
        if club_id not in {c.id for c in self.clubs()}:
            errors["member_club_id"] = "groups.error.club"
        elif "name" not in errors:
            # Compared in Python: SQLite lowers ASCII letters only.
            others = self.repo.list(
                self.repo.query().where(TrainingGroup.member_club_id == club_id)
            )
            if any(
                g.name.casefold() == name.casefold() and (existing is None or g.id != existing.id)
                for g in others
            ):
                errors["name"] = "groups.error.name_taken"
        discipline_id = str(value("discipline_id") or "")
        known = {d.id for d in self.disciplines()}
        if existing is not None and existing.discipline_id:
            known.add(existing.discipline_id)
        if discipline_id and discipline_id not in known:
            errors["discipline_id"] = "groups.error.discipline"
        coach_id, responsible_id = self._people(value, existing, errors)
        color = str(value("color", "sky") or "sky")
        if color not in COLORS:
            errors["color"] = "groups.error.color"
        note = str(value("note") or "").strip()
        if len(note) > NOTE_MAX:
            errors["note"] = "groups.error.note_long"
        active = value("is_active", True)
        if isinstance(active, str):
            active = active.lower() in ("1", "true", "on", "yes")
        capacity: int | None = None
        raw_capacity = value("capacity")
        if raw_capacity is not None and str(raw_capacity).strip() != "":
            try:
                capacity = int(str(raw_capacity).strip())
            except ValueError:
                capacity = 0
            if not 1 <= capacity <= waitlist.CAPACITY_MAX:
                errors["capacity"] = "groups.error.capacity"
        if errors:
            raise ValidationFailed(errors)
        return {
            "capacity": capacity,
            "name": name,
            "member_club_id": club_id,
            "discipline_id": discipline_id or None,
            "coach_user_id": coach_id or None,
            "responsible_user_id": responsible_id or None,
            "color": color,
            "note": note or None,
            "is_active": bool(active),
        }

    def _picked(
        self,
        value: Callable[[str], Any],
        existing: TrainingGroup | None,
        field: str,
        choices: Callable[[], list[User]],
        errors: dict[str, str],
        error: str,
    ) -> str:
        """The coach or the responsible person chosen in ``field``: someone the viewer may
        pick, or the group's own one. An empty choice keeps one the viewer cannot see:
        his form never offered him (``hidden_coach``)."""
        user_id = str(value(field) or "")
        if not user_id and existing is not None and self.hidden_coach(existing, field):
            user_id = getattr(existing, field) or ""
        if not user_id or (existing is not None and getattr(existing, field) == user_id):
            return user_id
        picked = next((u for u in choices() if u.id == user_id), None)
        if picked is None:
            errors[field] = error
        elif field == "responsible_user_id" and not self.reachable([picked]):
            # A person nobody can reach answers for nothing: contacts first.
            errors[field] = "groups.error.responsible_contact"
        return user_id

    def _people(
        self,
        value: Callable[[str], Any],
        existing: TrainingGroup | None,
        errors: dict[str, str],
    ) -> tuple[str, str]:
        """The coach and the responsible person. A group needs a coach or, without one,
        a responsible person: an account of the club with contact details. A coach who
        makes a group and names nobody leads it."""
        responsible_id = self._picked(
            value,
            existing,
            "responsible_user_id",
            self.responsibles,
            errors,
            "groups.error.responsible",
        )
        actor = self.ctx.actor
        if (
            existing is None
            and not value("coach_user_id")
            and not responsible_id
            and not actor.is_admin
            and actor.user_id
        ):
            # The coach who makes a group is its coach (the form picks him already).
            coach_id = actor.user_id
            if coach_id not in {u.id for u in self.coaches()}:
                errors["coach_user_id"] = "groups.error.coach"
        else:
            coach_id = self._picked(
                value, existing, "coach_user_id", self.coaches, errors, "groups.error.coach"
            )
        if not (coach_id or responsible_id):
            errors["coach_user_id"] = "groups.error.coach_or_responsible"
        return coach_id, responsible_id

    def create(self, raw: Mapping[str, Any]) -> TrainingGroup:
        self.perms.require(f"{GROUP}.create")
        data = self._clean(raw, None)
        group = self.repo.add(TrainingGroup(**data))
        self.session.flush()
        return group

    def update(self, group: TrainingGroup, raw: Mapping[str, Any], today: date) -> TrainingGroup:
        self.perms.require(f"{GROUP}.update")
        data = self._clean(raw, group)
        if data["member_club_id"] != group.member_club_id:
            # The members belong to the old club; they would vanish from the sheet.
            if self.session.execute(self._member_rows([group.id]).limit(1)).first():
                raise ValidationFailed({"member_club_id": "groups.error.club_has_members"})
            # Rows of people who left the old club must not come alive in the new one.
            for stale in self.member_repo.list(
                self._live_members().where(TrainingGroupMember.group_id == group.id)
            ):
                self.member_repo.update(stale, {"left_on": today})
        moved = data["member_club_id"] != group.member_club_id
        before = group.capacity
        if (
            before is not None
            and data["capacity"] is None
            and not moved
            and waitlist.waiting(self.session, self.ctx.club_id, [group.id])
        ):
            # Taking the limit off would move the whole queue in at once, and its order
            # could not be had back: the queue is emptied first, or the limit raised.
            raise ValidationFailed({"capacity": "groups.error.capacity_has_queue"})
        was_active = group.is_active
        self.repo.update(group, data)
        self.session.flush()
        if moved:  # the queue of the old club's athletes does not follow the group
            waitlist.drop_gone(self.session, self.ctx.club_id, today, group_id=group.id)
        after = group.capacity
        if before is None and after is not None:
            # A limit from now on: whoever left the club gives the place up (see
            # ``waitlist.release_gone``), so nobody comes back over the limit.
            waitlist.release_gone(self.session, self.ctx.club_id, today, group_id=group.id)
        raised = before is not None and (after is None or after > before)
        if raised or (group.is_active and not was_active):
            # The limit was raised or taken off, or the group trains again: those who
            # wait move in.
            waitlist.place_freed(self.session, self.ctx.club_id, group, today)
        return group

    # ---- members ------------------------------------------------------------------------

    def _live_members(self) -> Any:
        return self.member_repo.query().where(TrainingGroupMember.left_on.is_(None))

    def _member_rows(self, group_ids: Sequence[str], *columns: Any) -> Any:
        """Current members whose athlete is still in the database and in the club."""
        return (
            select(*(columns or (TrainingGroupMember, Athlete)))
            .join(Athlete, Athlete.id == TrainingGroupMember.athlete_id)
            .join(TrainingGroup, TrainingGroup.id == TrainingGroupMember.group_id)
            .where(
                # Somebody who moved to another member club no longer trains here.
                Athlete.member_club_id == TrainingGroup.member_club_id,
                TrainingGroupMember.club_id == self.ctx.club_id,
                TrainingGroupMember.group_id.in_(list(group_ids)),
                TrainingGroupMember.deleted_at.is_(None),
                TrainingGroupMember.left_on.is_(None),
                Athlete.deleted_at.is_(None),
            )
        )

    def members(self, group: TrainingGroup) -> list[tuple[TrainingGroupMember, Athlete]]:
        """Current members the viewer may see, by name."""
        stmt = self._member_rows([group.id]).order_by(Athlete.sort_name)
        return [(m, a) for m, a in self.session.execute(scoped(stmt, self.ctx))]

    def member_ids(self, group: TrainingGroup, day: date | None = None) -> list[str]:
        """Who is in the group now, or who was on ``day``: people who left later are on
        the sheets of the trainings before that. Whoever joined later is listed as
        well, so a group made today can mark last week."""
        stmt = self.member_repo.query().where(TrainingGroupMember.group_id == group.id)
        if day is None:
            stmt = stmt.where(TrainingGroupMember.left_on.is_(None))
        else:
            stmt = stmt.where(
                or_(TrainingGroupMember.left_on.is_(None), TrainingGroupMember.left_on > day)
            )
        return list(dict.fromkeys(m.athlete_id for m in self.member_repo.list(stmt)))

    def member_counts(self, group_ids: Sequence[str]) -> dict[str, int]:
        """How many people train in each group now (those who left the club for good,
        and are archived, are not counted)."""
        if not group_ids:
            return {}
        stmt = (
            self._member_rows(
                group_ids, TrainingGroupMember.group_id, func.count(TrainingGroupMember.id)
            )
            .where(Athlete.status == AthleteStatus.ACTIVE.value)
            .group_by(TrainingGroupMember.group_id)
        )
        return {gid: n for gid, n in self.session.execute(scoped(stmt, self.ctx))}

    def offered(
        self,
        group: TrainingGroup,
        q: str = "",
        picked: Iterable[str] = (),
        limit: int | None = CANDIDATES,
    ) -> tuple[list[Athlete], int]:
        """The athletes to tick in "add to the group", without those who already wait for a
        place: the picked ones, then the first ``limit`` the search finds; and how many it
        finds in all. A phone or a birth date is searched by whoever may read it."""
        waiting = [w.athlete.id for w in self.waiting(group)]
        stmt = self._candidates(group).where(Athlete.id.not_in(waiting))
        found = stmt.where(
            search(
                q,
                contacts=self.perms.can_read("athlete.contacts"),
                births=self.perms.can_read("athlete.core"),
            )
        )
        ids = found.with_only_columns(Athlete.id).order_by(None).subquery()
        total = int(self.session.scalar(select(func.count()).select_from(ids)) or 0)
        chosen = list(dict.fromkeys(picked))
        first = list(self.session.scalars(stmt.where(Athlete.id.in_(chosen)))) if chosen else []
        rest = found.where(Athlete.id.not_in([a.id for a in first]))
        return [*first, *self.session.scalars(rest.limit(limit))], total

    def candidates(self, group: TrainingGroup) -> list[Athlete]:
        """Active athletes of the group's club who are not in the group yet."""
        return list(self.session.scalars(self._candidates(group)))

    def _candidates(self, group: TrainingGroup) -> Select[tuple[Athlete]]:
        stmt = (
            select(Athlete)
            .where(
                Athlete.club_id == self.ctx.club_id,
                Athlete.deleted_at.is_(None),
                Athlete.status == AthleteStatus.ACTIVE.value,
                Athlete.member_club_id == group.member_club_id,
                Athlete.id.not_in(self.member_ids(group)),
            )
            .order_by(Athlete.sort_name, Athlete.id)
        )
        return scoped(stmt, self.ctx)

    def add_members(
        self,
        group: TrainingGroup,
        athlete_ids: Iterable[str],
        today: date,
        *,
        over_limit: bool = False,
    ) -> int:
        """Add athletes to the group. A group with a limit takes only as many as it has
        free places: more is refused (the queue is for them). ``over_limit`` adds them
        anyway; only an administrator may ask for it, and it is written to the audit
        log."""
        self.perms.require(f"{GROUP}.update")
        if over_limit and not self.ctx.actor.is_admin:
            raise PermissionDenied(f"{GROUP}.over_limit")
        wanted = list(dict.fromkeys(str(a) for a in athlete_ids if a))
        if not wanted:
            raise ValidationFailed({"athlete_ids": "groups.error.pick"})
        # Whoever left the club and still has a row here gives the place up first, so
        # the place is not counted twice when that athlete comes back. A place that
        # freed up unnoticed goes to the queue first, never past it.
        if group.capacity is not None:
            waitlist.release_gone(self.session, self.ctx.club_id, today, group_id=group.id)
        self._settle(group, today)
        already = set(self.member_ids(group))
        allowed = {a.id for a in self.candidates(group)}
        if any(a not in allowed and a not in already for a in wanted):
            raise ValidationFailed({"athlete_ids": "groups.error.athlete"})
        new = [a for a in wanted if a not in already]
        held = waitlist.taken(self.session, self.ctx.club_id, [group.id]).get(group.id, 0)
        over = group.capacity is not None and held + len(new) > group.capacity
        if new and over and not over_limit:
            full = group.capacity is not None and held >= group.capacity
            key = "groups.error.full" if full else "groups.error.not_enough_places"
            raise ValidationFailed({"athlete_ids": key})
        for athlete_id in new:
            self.member_repo.add(
                TrainingGroupMember(group_id=group.id, athlete_id=athlete_id, joined_on=today)
            )
        self.session.flush()
        # Whoever waited for this group is in it now.
        waitlist.leave_queue(self.session, self.ctx.club_id, group.id, new, today)
        if new and over:
            names = self.session.scalars(
                select(Athlete).where(Athlete.id.in_(new)).order_by(Athlete.sort_name)
            )
            record(
                self.session,
                waitlist.AUDIT_OVER_LIMIT,
                "training_group",
                group.id,
                summary="members added over the limit of places",
                # Field names with a label of their own (``groups.field.<name>``), and
                # names next to the ids: the journal is read by people.
                changes={
                    "capacity": [group.capacity, group.capacity],
                    "places_taken": [held, held + len(new)],
                    "added_athletes": [None, ", ".join(a.full_name for a in names)],
                    "added_athlete_ids": [None, new],
                },
            )
        return len(new)

    def remove_member(self, group: TrainingGroup, athlete_id: str, today: date) -> None:
        """The athlete leaves the group; the record of having trained in it stays."""
        self.perms.require(f"{GROUP}.update")
        stmt = self._live_members().where(
            TrainingGroupMember.group_id == group.id,
            TrainingGroupMember.athlete_id == athlete_id,
        )
        member = next(iter(self.member_repo.list(stmt)), None)
        if member is None:
            raise NotFound(f"TrainingGroupMember {athlete_id}")
        self.member_repo.update(member, {"left_on": today})
        # The place goes to the first of the queue, in this transaction.
        waitlist.place_freed(self.session, self.ctx.club_id, group, today)

    # ---- places and the waiting list ----------------------------------------------------

    def settle(self, group: TrainingGroup, today: date) -> bool:
        """A group with free places and people in its queue: the queue moves in now.
        Normally the change that freed the place did it; this catches a place freed
        without it (the reaction to an athlete who left the club failed, or the
        application stopped right after that change). Answers whether anybody moved
        in. The routes that add to a group or to its queue call it and commit before
        the change itself, so a refusal of that change never undoes the move-in and
        the counter of places agrees with the refusal."""
        self.perms.require(f"{GROUP}.update")
        return bool(self._settle(group, today))

    def _settle(self, group: TrainingGroup, today: date) -> list[str]:
        if group.capacity is None or not group.is_active:
            return []
        here = self.places([group])[group.id]
        if here.free and here.waiting:
            return waitlist.place_freed(self.session, self.ctx.club_id, group, today)
        return []

    def places(self, groups: Sequence[TrainingGroup]) -> dict[str, Places]:
        """The limit, the taken places and the length of the queue of each group."""
        return waitlist.places(self.session, self.ctx.club_id, groups)

    def waiting(self, group: TrainingGroup) -> list[Waiting]:
        """The queue of the group with positions; only athletes the viewer may see."""
        rows = waitlist.queue(self.session, self.ctx.club_id, group.id)
        if not rows:
            return []
        stmt = select(Athlete.id).where(Athlete.id.in_([a.id for _e, a in rows]))
        visible = set(self.session.scalars(scoped(stmt, self.ctx)))
        return [
            Waiting(position, entry, athlete)
            for position, (entry, athlete) in enumerate(rows, start=1)
            if athlete.id in visible
        ]

    def add_waiting(
        self, group: TrainingGroup, athlete_ids: Iterable[str], note: Any, today: date
    ) -> int:
        """Put athletes at the end of the queue of a full group; those already in it are
        skipped. A member of the group never waits for it."""
        self.perms.require(f"{GROUP}.update")
        wanted = list(dict.fromkeys(str(a) for a in athlete_ids if a))
        text = " ".join(str(note or "").split())
        errors: dict[str, str] = {}
        if not wanted:
            errors["athlete_ids"] = "groups.error.pick"
        if len(text) > waitlist.NOTE_MAX:
            errors["note"] = "groups.error.waitlist_note_long"
        if errors:
            raise ValidationFailed(errors)
        if group.capacity is None:
            raise ValidationFailed({"athlete_ids": "groups.error.no_limit"})
        if not group.is_active:
            raise ValidationFailed({"athlete_ids": "groups.error.waitlist_inactive"})
        self._settle(group, today)
        if not self.places([group])[group.id].full:
            raise ValidationFailed({"athlete_ids": "groups.error.has_places"})
        if set(wanted) & set(self.member_ids(group)):
            raise ValidationFailed({"athlete_ids": "groups.error.already_member"})
        rows = waitlist.queue(self.session, self.ctx.club_id, group.id)
        in_queue = {a.id for _e, a in rows}
        allowed = {a.id for a in self.candidates(group)}
        if any(a not in allowed and a not in in_queue for a in wanted):
            raise ValidationFailed({"athlete_ids": "groups.error.athlete"})
        new = [a for a in wanted if a not in in_queue]
        for index, athlete_id in enumerate(new, start=len(rows) + 1):
            self.wait_repo.add(
                WaitlistEntry(
                    group_id=group.id,
                    athlete_id=athlete_id,
                    position=index,
                    added_on=today,
                    note=text or None,
                )
            )
        self.session.flush()
        waitlist.renumber(self.session, self.ctx.club_id, group.id)
        return len(new)

    def move_waiting(
        self,
        group: TrainingGroup,
        entry_id: str,
        *,
        position: int | None = None,
        direction: str = "",
    ) -> None:
        """Move an entry to ``position`` (1 is the first), or one step "up" / "down"."""
        self.perms.require(f"{GROUP}.update")
        entries = [e for e, _a in waitlist.queue(self.session, self.ctx.club_id, group.id)]
        index = next((i for i, e in enumerate(entries) if e.id == entry_id), None)
        if index is None:
            raise NotFound(f"WaitlistEntry {entry_id}")
        if position is not None:
            target = position - 1
        elif direction in ("up", "down"):
            target = index + (-1 if direction == "up" else 1)
        else:
            raise ValidationFailed({"position": "groups.error.position"})
        if position is not None and position < 1:
            raise ValidationFailed({"position": "groups.error.position"})
        target = max(0, min(target, len(entries) - 1))
        entries.insert(target, entries.pop(index))
        for number, entry in enumerate(entries, start=1):
            if entry.position != number:
                self.wait_repo.update(entry, {"position": number})
        self.session.flush()

    def remove_waiting(self, group: TrainingGroup, entry_id: str, today: date) -> None:
        """Take an entry out of the queue; the record that the athlete waited stays."""
        self.perms.require(f"{GROUP}.update")
        entry = self.wait_repo.get(entry_id)
        if entry.group_id != group.id or entry.ended_on is not None:
            raise NotFound(f"WaitlistEntry {entry_id}")
        waitlist.end(entry, today, waitlist.REMOVED)
        self.session.flush()
        waitlist.renumber(self.session, self.ctx.club_id, group.id)
        self.session.flush()

    def waiting_of_athlete(self, athlete: Athlete) -> list[tuple[TrainingGroup, int]]:
        """Groups (visible to the viewer) the athlete waits for, with the position."""
        visible = {g.id: g for g in self.groups()}
        stmt = self.wait_repo.query().where(
            WaitlistEntry.athlete_id == athlete.id, WaitlistEntry.ended_on.is_(None)
        )
        found = []
        for entry in self.wait_repo.list(stmt):
            group = visible.get(entry.group_id)
            position = (
                waitlist.position_of(self.session, self.ctx.club_id, group.id, athlete.id)
                if group is not None
                else None
            )
            if group is not None and position is not None:
                found.append((group, position))
        return sorted(found, key=lambda row: row[0].name)

    # ---- slots --------------------------------------------------------------------------

    def slots(self, groups: Sequence[TrainingGroup], today: date) -> list[TrainingSlot]:
        """Slots that are not taken off the schedule, by weekday and time."""
        if not groups:
            return []
        stmt = (
            self.slot_repo.query()
            .where(TrainingSlot.group_id.in_([g.id for g in groups]))
            .order_by(TrainingSlot.weekday, TrainingSlot.starts_at)
        )
        return [s for s in self.slot_repo.list(stmt) if s.current(today)]

    def add_slot(self, group: TrainingGroup, raw: Mapping[str, Any], today: date) -> TrainingSlot:
        self.perms.require(f"{GROUP}.update")
        errors: dict[str, str] = {}
        try:
            weekday = int(str(raw.get("weekday") or ""))
        except ValueError:
            weekday = 0
        if weekday not in WEEKDAYS:
            errors["weekday"] = "groups.error.weekday"
        start, end = parse_hhmm(raw.get("starts_at")), parse_hhmm(raw.get("ends_at"))
        if start is not None and not str(raw.get("ends_at") or "").strip():
            end = default_end(start)  # no end given: the training lasts the usual time
        if start is None:
            errors["starts_at"] = "groups.error.time"
        if end is None:
            errors["ends_at"] = "groups.error.time"
        elif start is not None and end <= start:
            errors["ends_at"] = "groups.error.time_order"
        place = " ".join(str(raw.get("place") or "").split())
        if len(place) > PLACE_MAX:
            errors["place"] = "groups.error.place_long"
        started_on = today
        if raw.get("started_on"):
            try:
                started_on = date.fromisoformat(str(raw["started_on"]))
            except ValueError:
                errors["started_on"] = "groups.error.date"
        if not errors and (
            any(s.weekday == weekday and s.starts_at == start for s in self.slots([group], today))
            # A single training was moved to one of these days at this hour: two
            # trainings would share one attendance sheet.
            or any(
                c.kind == sessions.MOVED
                and c.new_date is not None
                and c.new_date >= started_on
                and c.new_date.isoweekday() == weekday
                and c.new_starts_at == start
                for c in sessions.live_changes_of(
                    self.session, self.ctx.club_id, group.id, started_on, None
                )
            )
        ):
            errors["starts_at"] = "groups.error.slot_taken"
        if errors:
            raise ValidationFailed(errors)
        assert start is not None and end is not None
        slot = self.slot_repo.add(
            TrainingSlot(
                group_id=group.id,
                weekday=weekday,
                starts_at=start,
                ends_at=end,
                place=place or None,
                started_on=started_on,
            )
        )
        self.session.flush()
        return slot

    def end_slot(self, group: TrainingGroup, slot_id: str, today: date) -> None:
        """Take a slot off the schedule from today on. Past weeks keep it for the days
        it was there; one that had not started yet is gone everywhere. Refused while a
        coming training of the slot is changed."""
        self.perms.require(f"{GROUP}.update")
        slot = self.slot_repo.get(slot_id)
        if slot.group_id != group.id or not slot.current(today):
            raise NotFound(f"TrainingSlot {slot_id}")
        # A change of a day the slot no longer has would vanish without a word, though the
        # group may have been told about it. (A group that is off has no trainings, and its
        # changes cannot be opened to withdraw them.)
        ahead = sessions.changes_of(self.session, self.ctx.club_id, [group.id], today, None)
        if group.is_active and any(c.slot_id == slot.id and c.held_on >= today for c in ahead):
            raise ValidationFailed({"_": "groups.error.slot_changed"})
        self.slot_repo.update(slot, {"ended_on": today - timedelta(days=1)})

    # ---- the week -----------------------------------------------------------------------

    def week(
        self, monday: date, *, today: date, member_club_id: str = "", mine: bool = False
    ) -> list[Day]:
        """Seven days from ``monday`` with the trainings of the visible groups, the changes
        of single trainings applied. ``mine``: only those the viewer leads (``leads``)."""
        groups = {g.id: g for g in self.groups(member_club_id=member_club_id)}
        days = [Day(monday + timedelta(days=i)) for i in range(7)]
        if not groups:
            return days
        occurrences = sessions.trainings_between(
            self.session, self.ctx.club_id, list(groups), monday, days[-1].day
        )
        me = self.ctx.actor.user_id
        if mine:
            occurrences = [o for o in occurrences if self.leads(groups[o.slot.group_id], o, me)]
        counts = self.member_counts(list(groups))
        access = self.attendance_access()
        club_of = {source_of(g.id): g.member_club_id for g in groups.values()}
        marked: dict[tuple[str | None, date, str], tuple[str, int]] = {}
        if access.read:
            recorded = list(
                self.session.scalars(
                    select(AttendanceSession).where(
                        AttendanceSession.club_id == self.ctx.club_id,
                        AttendanceSession.deleted_at.is_(None),
                        AttendanceSession.held_on >= monday,
                        AttendanceSession.held_on <= days[-1].day,
                        took_place(),
                        AttendanceSession.source.in_([source_of(g) for g in groups]),
                    )
                )
            )
            present = counts_by_session(self.session, [s.id for s in recorded])
            for s in recorded:
                if club_of.get(s.source or "") != s.member_club_id:
                    continue  # recorded before the group moved to another club
                start = s.start_time.strftime("%H:%M") if s.start_time else ""
                marked[(s.source, s.held_on, start)] = (s.id, present[s.id]["present"])
        for o in occurrences:
            group = groups[o.slot.group_id]
            hit = None if o.struck else marked.get((source_of(group.id), o.day, o.starts_at))
            href = None
            if access.mark and o.day <= today and not o.struck:
                href = sheet_href(group.id, o.day, o.starts_at)
            elif hit is not None:
                href = f"/attendance/sessions/{hit[0]}"
            days[(o.day - monday).days].cells.append(
                Cell(
                    training=o,
                    group=group,
                    members=counts.get(group.id, 0),
                    session_id=hit[0] if hit else None,
                    present=hit[1] if hit else None,
                    href=href,
                    own=self.leads(group, o, me),
                )
            )
        return days

    @staticmethod
    def leads(group: TrainingGroup, training: Occurrence, user_id: str | None) -> bool:
        """Is this training on the person's day: the coach and the responsible person of
        the group; with a substitute, the substitute instead of the coach."""
        if not user_id:
            return False
        if training.substitute_id is None:
            return user_id in (group.coach_user_id, group.responsible_user_id)
        if user_id == training.substitute_id:
            return True  # also when they became the coach of the group since
        return user_id == group.responsible_user_id and user_id != group.coach_user_id

    def led_by(self, user_id: str, day: date) -> list[Cell]:
        """The trainings of ``day`` this person leads, among those the viewer may see. The
        changes are applied: a training somebody else takes is not here, one this person
        takes for a colleague is, and so is one moved to this day. A cancelled or
        moved-away training stays, crossed out (``Cell.struck``)."""
        week = self.week(monday_of(day), today=self.ctx.today())
        cells = week[day.isoweekday() - 1].cells
        return [c for c in cells if self.leads(c.group, c.training, user_id)]

    def substitutes_any(self, first: date, last: date) -> bool:
        """Does the viewer take somebody's training in these days?"""
        me = self.ctx.actor.user_id
        return bool(me) and me in self._substitute_ids(first, last)

    def _substitute_ids(self, first: date, last: date) -> set[str]:
        ids = [g.id for g in self.groups()]
        changes = sessions.changes_of(self.session, self.ctx.club_id, ids, first, last)
        return {c.substitute_user_id for c in changes if c.substitute_user_id}

    def substitutes_between(self, first: date, last: date) -> list[User]:
        """Who takes somebody's training of the visible groups in these days."""
        ids = self._substitute_ids(first, last)
        return list(self.session.scalars(self._staff().where(User.id.in_(ids)))) if ids else []

    def today(self, today: date) -> list[Cell]:
        """Today's trainings: those the viewer leads (``led_by``) when the viewer has own
        groups or takes a training for a colleague; else all of them."""
        cells = self.week(monday_of(today), today=today)[today.isoweekday() - 1].cells
        led = [c for c in cells if c.own]
        return led if led or self.leads_any() else cells

    def of_athlete(self, athlete: Athlete, today: date) -> list[tuple[TrainingGroup, Any]]:
        """Groups the athlete trains in (visible to the viewer) with their weekly times."""
        visible = {g.id: g for g in self.groups()}
        stmt = self._live_members().where(TrainingGroupMember.athlete_id == athlete.id)
        mine = [visible[m.group_id] for m in self.member_repo.list(stmt) if m.group_id in visible]
        mine.sort(key=lambda g: g.name)
        slots = self.slots(mine, today)
        return [(g, slot_summary(s for s in slots if s.group_id == g.id)) for g in mine]


def group_service(session: Session, ctx: ClubContext) -> GroupService:
    return GroupService(session, ctx, PermissionService(session, ctx.actor))


def day_trainings(session: Session, ctx: ClubContext, day: date) -> list[Training]:
    """``attendance.roster_source`` shortcuts: the trainings of the day by the schedule,
    each with the way to its marking sheet (or to the recorded session for those who
    only read attendance; none while the training is not marked)."""
    svc = group_service(session, ctx)
    if not svc.perms.can(f"{GROUP}.read") or not in_range(day):
        return []
    # Every group the viewer may see, not only the viewer's own: a coach covers for a
    # colleague. The own ones come first.
    today = ctx.today()
    week = svc.week(monday_of(day), today=today)
    access = svc.attendance_access()
    # The marking page is the viewer's to open, and the day can be marked: without either
    # a training has no address.
    known = (access.read or access.mark) and day <= today
    cells = week[day.isoweekday() - 1].cells
    # Several member clubs may have a group of the same name: say whose it is.
    clubs = {c.id: c.label for c in svc.clubs()}
    if len({c.group.member_club_id for c in cells}) < 2:
        clubs = {}
    people = svc.people(c.training.substitute_id for c in cells)
    t = get_translator(get_settings().default_locale)
    found = []
    for c in cells:
        own_club = clubs.get(c.group.member_club_id)
        off = closed_of(c.training, day)
        if off is not None:
            # As it was planned. Its address names the training for a scan (the page
            # does not link to it).
            found.append(
                Training(
                    label=c.group.name,
                    href=sheet_href(c.group.id, day, c.slot.starts_at) if known else "",
                    time=c.slot.starts_at,
                    end=c.slot.ends_at,
                    note=" · ".join(p for p in (own_club, c.slot.place) if p),
                    color=c.group.color,
                    total=c.members,
                    own=c.own,
                    closed=off,
                    source=source_of(c.group.id),
                )
            )
        if c.struck:
            continue
        substitute = people.get(c.training.substitute_id or "")
        found.append(
            Training(
                label=c.group.name,
                href=c.href or "",
                time=c.starts_at,
                # The end the coach set on the schedule: a QR scan counts until then.
                end=c.ends_at,
                note=" · ".join(
                    part
                    for part in (
                        own_club,
                        c.place,
                        t.gettext("groups.change.led_by", name=substitute.display_name)
                        if substitute is not None
                        else None,
                    )
                    if part
                ),
                color=c.group.color,
                total=c.members,
                present=c.present,
                own=c.own,
                source=source_of(c.group.id),
            )
        )
    return sorted(found, key=lambda x: x.time)


def closed_of(training: Occurrence, day: date) -> Closed | None:
    """What the attendance module is told about a training that does not take place on
    ``day`` as it was planned; None when it does (also when only the place or the coach
    changed)."""
    change = training.change
    if change is None or change.held_on != day:
        return None
    if change.kind == sessions.CANCELLED:
        return Closed(reason=change.reason or "")
    if change.kind == sessions.MOVED and (
        training.struck or training.starts_at != training.slot.starts_at
    ):
        return Closed(
            moved=True,
            reason=change.reason or "",
            day=change.new_date,
            time=change.new_starts_at or "",
        )
    return None


def training_closed(
    session: Session, ctx: ClubContext, value: str, day: date, start: str
) -> Closed | None:
    """``attendance.roster_source``: why the training of the group ``value`` planned for
    ``day`` at ``start`` cannot be marked. No viewer: a rule of the schedule."""
    if not in_range(day):
        return None
    occurrences = sessions.trainings_between(session, ctx.club_id, [value], day, day)
    off = sessions.closed_by(occurrences, day, start)
    return closed_of(off, day) if off is not None else None


def training_leader(
    session: Session, ctx: ClubContext, value: str, day: date, start: str
) -> str | None:
    """``attendance.roster_source``: who leads the training of the group ``value`` on
    ``day`` at ``start``: the substitute, else the coach of the group; the responsible
    person only of a group that has no coach. No viewer: a rule of the schedule."""
    group = session.scalar(
        select(TrainingGroup).where(
            TrainingGroup.id == value,
            TrainingGroup.club_id == ctx.club_id,
            TrainingGroup.deleted_at.is_(None),
        )
    )
    if group is None:
        return None
    if in_range(day):
        for o in sessions.trainings_between(session, ctx.club_id, [value], day, day):
            if o.day == day and o.starts_at == start and o.substitute_id:
                return o.substitute_id
    return group.coach_user_id or group.responsible_user_id


def coach_trainings(
    session: Session, ctx: ClubContext, day: date, user_id: str | None = None
) -> list[Cell]:
    """The trainings a coach has on ``day``, the changes of single trainings applied: the
    substitute has the training and the coach who is replaced does not
    (``GroupService.led_by``). The one place that answers "whose training is it": use it
    for a coach's day and for whatever is counted per coach. ``user_id``: whose; the
    viewer by default. Only groups the viewer may see."""
    svc = group_service(session, ctx)
    who = user_id or ctx.actor.user_id
    if not who or not svc.perms.can(f"{GROUP}.read") or not in_range(day):
        return []
    return svc.led_by(who, day)


def source_names(session: Session, ctx: ClubContext) -> list[SourceName]:
    """``attendance.roster_source``: the groups the viewer sees, switched off or not."""
    svc = group_service(session, ctx)
    groups = svc.groups(include_inactive=True)
    labels = svc.labels(groups)
    return [SourceName(g.id, labels[g.id], svc.owns(g)) for g in groups]


def resolve_roster(session: Session, ctx: ClubContext, value: str, day: date) -> Roster | None:
    """``attendance.roster_source`` for "group:<id>": who was in the group on ``day``,
    for a viewer who may see it (also a switched-off group, so its old sessions reopen
    with the same people)."""
    svc = group_service(session, ctx)
    if not svc.perms.can(f"{GROUP}.read"):
        return None
    try:
        group = svc.get(value)
    except NotFound:
        return None
    return Roster(
        label=group.name,
        member_club_id=group.member_club_id,
        discipline_id=group.discipline_id,
        athlete_ids=svc.member_ids(group, day),
        back_href="/schedule",
        color=group.color,
    )
