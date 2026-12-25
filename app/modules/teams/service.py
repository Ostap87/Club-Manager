"""Teams: visibility, writes (with the propose flow) and the rows shared by the team
page, the CSV export and the print sheet.

Visibility rules:

* Teams: an admin sees every team; a coach sees the teams of the member clubs they are
  assigned to (no club -> no teams).
* Athletes on a team: shown in full when the athlete is visible to the viewer through the
  regular athlete scope (``athletes.queries.scoped``) and ``athlete.core`` is readable;
  shown with the shared fields only when another member club shares the athlete with
  the viewer (``athletes.sharing``) and the share includes a name; otherwise the row is
  hidden and only counted ("1 athlete hidden").
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import date, datetime
from typing import Any
from urllib.parse import urlsplit

from sqlalchemy import ColumnElement, Select, false, func, select
from sqlalchemy.orm import Session

from app.core.audit.service import record
from app.core.changes.service import ChangeRequestService
from app.core.context import ClubContext
from app.core.errors import ValidationFailed
from app.core.events.bus import bus
from app.core.i18n import Translator
from app.core.models import LEADING_CLUB_ROLES, ChangeRequest, User, UserClub
from app.core.names import sort_key
from app.core.rbac.admin_rights import visible_users
from app.core.rbac.permissions import Decision
from app.core.rbac.service import PermissionDenied, PermissionService
from app.core.reports import ReportColumn, RunContext
from app.core.search import matches, words
from app.core.tenancy import NotFound, TenantRepository
from app.core.watch import count_export
from app.modules.athletes.disciplines import expand_ids
from app.modules.athletes.domain import age_on
from app.modules.athletes.models import Athlete, Discipline, MemberClub
from app.modules.athletes.queries import has_disciplines, in_clubs, scoped, search
from app.modules.athletes.records import Cleaner, jsonable
from app.modules.athletes.service import CORE, DisciplineService, MemberClubService
from app.modules.athletes.sharing import ShareService
from app.modules.competitions.models import Registration, Tournament
from app.modules.teams.events import TeamCreated, TeamMemberAdded, TeamUpdated
from app.modules.teams.models import (
    LegKind,
    MemberRole,
    MemberStatus,
    StaffRole,
    Team,
    TeamLeg,
    TeamLegPerson,
    TeamMember,
    TeamStaff,
    TeamStatus,
    Transport,
)

TEAM = "team"
NAME_KEYS = ("full_name", "name", "last_name", "first_name")
# Shared columns any of which tells the age group.
AGE_KEYS = frozenset({"birth_date", "age", "age_group"})
PICKER_ROWS = 500
TEAM_FIELDS = (
    "name",
    "tournament_id",
    "discipline_id",
    "member_club_id",
    "starts_on",
    "ends_on",
    "destination",
    "status",
    "notes",
)
MEMBER_FIELDS = (
    "role",
    "status",
    "discipline_id",
    "weight_class",
    "age_category",
    "travels",
    "needs_accommodation",
    "notes",
)
ACTIVE_STATUSES = (TeamStatus.DRAFT.value, TeamStatus.CONFIRMED.value, TeamStatus.TRAVELLING.value)
# Roster columns taken from the athletes report vocabulary (only readable ones are used).
ATHLETE_COLUMNS = ("last_name", "first_name", "birth_date", "club", "belt", "phone")
SECTIONS = ("roster", "staff", "logistics")


class _TeamRepo(TenantRepository[Team]):
    model = Team


class _MemberRepo(TenantRepository[TeamMember]):
    model = TeamMember


class _StaffRepo(TenantRepository[TeamStaff]):
    model = TeamStaff


class _LegRepo(TenantRepository[TeamLeg]):
    model = TeamLeg


@dataclass
class Saved:
    obj: Any | None
    change: ChangeRequest | None = None

    @property
    def proposed(self) -> bool:
        return self.change is not None


@dataclass
class Access:
    """How much of an athlete the viewer may see: everything, some shared columns, or
    nothing."""

    full: bool = False
    shared: frozenset[str] = frozenset()

    @property
    def visible(self) -> bool:
        return self.full or bool(self.shared & set(NAME_KEYS))


@dataclass
class RosterColumn:
    key: str
    label_key: str
    kind: str = "text"


@dataclass
class RosterRow:
    member: TeamMember
    athlete: Athlete
    name: str
    cells: dict[str, Any]


@dataclass
class Roster:
    columns: list[RosterColumn]
    rows: list[RosterRow]
    hidden: int
    hidden_ids: set[str] = field(default_factory=set)

    @property
    def confirmed(self) -> int:
        return sum(1 for r in self.rows if r.member.status == MemberStatus.CONFIRMED.value)


@dataclass
class TeamCard:
    team: Team
    total: int
    confirmed: int
    staff: int
    next_leg: TeamLeg | None


def _shared_names(a: Athlete, columns: frozenset[str]) -> list[str | None]:
    """The parts of the name another club shared."""
    parts = [a.full_name] if columns & {"full_name", "name"} else []
    keys = ("last_name", "first_name", "patronymic", "nickname")
    return [*parts, *(getattr(a, k) for k in keys if k in columns)]


def wall_clock(ctx: ClubContext) -> datetime:
    """The club's wall clock without its zone: what ``TeamLeg.starts_at`` holds (a
    departure is written the way people say it, "on the 5th at 07:30", in the club's own
    time), so the two compare. Not for a column that holds a moment in UTC."""
    return ctx.local_now().replace(microsecond=0, tzinfo=None)


class TeamService:
    def __init__(
        self,
        session: Session,
        ctx: ClubContext,
        perms: PermissionService,
        t: Translator,
        today: date | None = None,
    ) -> None:
        self.session = session
        self.ctx = ctx
        self.perms = perms
        self.t = t
        self.today = today or ctx.today()
        self.teams = _TeamRepo(session, ctx)
        self.members = _MemberRepo(session, ctx)
        self.staff_repo = _StaffRepo(session, ctx)
        self.legs = _LegRepo(session, ctx)
        self.clubs = MemberClubService(session, ctx)
        self.share = ShareService(session, ctx, perms, t, self.today)

    # ---- permissions ----------------------------------------------------------------

    @property
    def is_admin(self) -> bool:
        return self.ctx.actor.is_admin

    def decision(self, action: str) -> Decision:
        return self.perms.decision(f"{TEAM}.{action}")

    def can_write(self) -> bool:
        return self.decision("create") == Decision.ALLOW

    def can_edit(self) -> bool:
        return self.decision("update") in (Decision.ALLOW, Decision.PROPOSE)

    def can_export(self) -> bool:
        return self.perms.can(f"{TEAM}.export")

    def my_clubs(self) -> set[str]:
        return self.clubs.coach_clubs(self.ctx.actor.user_id)

    def owner_clubs(self) -> Sequence[MemberClub]:
        """Member clubs a team may belong to (coach: own clubs)."""
        return self.clubs.visible()

    # ---- teams: reads ---------------------------------------------------------------

    def query(self) -> Select[tuple[Team]]:
        stmt = self.teams.query()
        if not self.is_admin:
            mine = self.my_clubs()
            stmt = stmt.where(Team.member_club_id.in_(mine)) if mine else stmt.where(false())
        return stmt

    def find(
        self,
        *,
        status: str = "",
        when: str = "",
        club: str = "",
        discipline: str = "",
        q: str = "",
    ) -> list[Team]:
        stmt = self.query()
        if status:
            stmt = stmt.where(Team.status == status)
        if when == "upcoming":
            stmt = stmt.where(
                func.coalesce(Team.ends_on, Team.starts_on) >= self.today,
                Team.status.in_(ACTIVE_STATUSES),
            )
        elif when == "past":
            stmt = stmt.where(
                (func.coalesce(Team.ends_on, Team.starts_on) < self.today)
                | Team.status.in_((TeamStatus.FINISHED.value, TeamStatus.CANCELLED.value))
            )
        if club:
            stmt = stmt.where(Team.member_club_id == club)
        if discipline:
            ids = expand_ids(self.session, self.ctx, [discipline])
            stmt = stmt.where(Team.discipline_id.in_(ids))
        stmt = stmt.order_by(
            Team.starts_on.is_(None), Team.starts_on.desc().nulls_last(), Team.name, Team.id
        )
        found = list(self.teams.list(stmt))
        if not q.strip():
            return found
        terms = words(q)
        return [t for t in found if terms and matches(terms, t.name, t.destination)]

    def get(self, team_id: str, *, include_deleted: bool = False) -> Team:
        team = self.teams.get(team_id, include_deleted=include_deleted)
        if not self.is_admin and team.member_club_id not in self.my_clubs():
            raise NotFound(f"Team {team_id}")
        return team

    def upcoming(self, limit: int = 3) -> list[TeamCard]:
        teams = [
            t
            for t in self.find(when="upcoming")
            if t.status != TeamStatus.CANCELLED.value and t.starts_on is not None
        ]
        teams.sort(key=lambda t: t.starts_on or self.today)
        return self.cards(teams[:limit])

    def cards(self, teams: Sequence[Team]) -> list[TeamCard]:
        ids = [t.id for t in teams]
        if not ids:
            return []
        totals: dict[str, int] = {}
        confirmed: dict[str, int] = {}
        for team_id, status, n in self.session.execute(
            select(TeamMember.team_id, TeamMember.status, func.count())
            .where(TeamMember.team_id.in_(ids), TeamMember.deleted_at.is_(None))
            .group_by(TeamMember.team_id, TeamMember.status)
        ):
            totals[team_id] = totals.get(team_id, 0) + n
            if status == MemberStatus.CONFIRMED.value:
                confirmed[team_id] = n
        staff = dict(
            self.session.execute(
                select(TeamStaff.team_id, func.count())
                .where(TeamStaff.team_id.in_(ids), TeamStaff.deleted_at.is_(None))
                .group_by(TeamStaff.team_id)
            ).all()
        )
        now = wall_clock(self.ctx)
        legs: dict[str, TeamLeg] = {}
        for leg in self.legs.list(
            self.legs.query()
            .where(TeamLeg.team_id.in_(ids), TeamLeg.starts_at >= now)
            .order_by(TeamLeg.starts_at.nulls_first())
        ):
            legs.setdefault(leg.team_id, leg)
        return [
            TeamCard(
                t, totals.get(t.id, 0), confirmed.get(t.id, 0), staff.get(t.id, 0), legs.get(t.id)
            )
            for t in teams
        ]

    def for_athlete(self, athlete: Athlete) -> list[tuple[Team, TeamMember]]:
        stmt = (
            select(Team, TeamMember)
            .join(TeamMember, TeamMember.team_id == Team.id)
            .where(
                TeamMember.athlete_id == athlete.id,
                TeamMember.deleted_at.is_(None),
                Team.id.in_(self.query().with_only_columns(Team.id)),
            )
            .order_by(Team.starts_on.desc().nulls_last())
        )
        return [(t, m) for t, m in self.session.execute(stmt).unique().all()]

    # ---- reference data ---------------------------------------------------------------

    def tournaments(self) -> list[Tournament]:
        from app.modules.competitions.service import TournamentService

        if not self.perms.can_read("tournament"):
            return []
        return list(TournamentService(self.session, self.ctx, self.perms).list())

    def disciplines(self) -> Sequence[Discipline]:
        return DisciplineService(self.session, self.ctx).list(active_only=True)

    def staff_users(self) -> list[User]:
        """Users of this club who can be picked as staff (coaches and admins)."""
        return list(
            self.session.scalars(
                select(User)
                .join(UserClub, UserClub.user_id == User.id)
                .where(
                    UserClub.club_id == self.ctx.club_id,
                    UserClub.club_role.in_(LEADING_CLUB_ROLES),
                    User.is_active.is_(True),
                    User.deleted_at.is_(None),
                    visible_users(self.ctx.actor),
                )
                .order_by(User.display_name)
            )
        )

    # ---- teams: writes ----------------------------------------------------------------

    def clean(self, raw: Mapping[str, Any], team: Team | None = None) -> dict[str, Any]:
        c = Cleaner(raw, "teams")
        tournaments = {t.id: t for t in self.tournaments()}
        if team is not None and team.tournament_id and team.tournament_id not in tournaments:
            tournaments[team.tournament_id] = team.tournament  # keep a link the user can't list
        tid = c.choice("tournament_id", set(tournaments))
        tour = tournaments.get(tid) if tid else None
        disciplines = {d.id for d in self.disciplines()}
        if team is not None and team.discipline_id:
            disciplines.add(team.discipline_id)
        owner_ids = {m.id for m in self.owner_clubs()}
        if team is not None and team.member_club_id and self.is_admin:
            owner_ids.add(team.member_club_id)
        values: dict[str, Any] = {
            "name": c.text("name", 200),
            "tournament_id": tid,
            "discipline_id": c.choice("discipline_id", disciplines),
            "member_club_id": c.choice("member_club_id", owner_ids, required=not self.is_admin),
            "starts_on": c.day("starts_on"),
            "ends_on": c.day("ends_on"),
            "destination": c.text("destination", 200),
            "status": c.choice("status", [s.value for s in TeamStatus]) or TeamStatus.DRAFT.value,
            "notes": c.long_text("notes", 4000),
        }
        # A tournament fills what was left empty.
        if tour is not None:
            values["name"] = values["name"] or tour.name
            values["starts_on"] = values["starts_on"] or tour.starts_on
            values["ends_on"] = values["ends_on"] or tour.ends_on
            values["destination"] = values["destination"] or tour.location
        if not values["name"]:
            c.error("name", "athletes.error.required")
        start, end = values["starts_on"], values["ends_on"]
        if start and end and end < start:
            c.error("ends_on", "teams.error.ends_before_start")
        c.done()
        return values

    def snapshot(self, obj: Any, fields: Iterable[str]) -> dict[str, Any]:
        return {f: jsonable(getattr(obj, f)) for f in fields}

    def create(self, raw: Mapping[str, Any]) -> Team:
        # Creating a whole team is not proposable: a team is a container that is filled
        # step by step (members, staff, legs), which a single change request cannot carry.
        self.perms.require(f"{TEAM}.create")
        values = self.clean(raw)
        team = self.teams.add(Team(**values))
        self.session.flush()
        bus.publish(
            self.session,
            TeamCreated(club_id=self.ctx.club_id, actor_id=self.ctx.actor.user_id, team_id=team.id),
        )
        return team

    def update(self, team: Team, raw: Mapping[str, Any]) -> Saved:
        decision = self.perms.require(f"{TEAM}.update", allow_propose=True)
        values = self.clean({**self.snapshot(team, TEAM_FIELDS), **raw}, team)
        before = self.snapshot(team, TEAM_FIELDS)
        changed = {k: jsonable(v) for k, v in values.items() if jsonable(v) != before.get(k)}
        if not changed:
            return Saved(team)
        if decision == Decision.PROPOSE:
            cr = ChangeRequestService(self.session, self.ctx).propose(
                "team",
                "update",
                changed,
                before={k: before.get(k) for k in changed},
                entity_id=team.id,
            )
            return Saved(None, cr)
        return Saved(self.apply_update(team, values))

    def apply_update(self, team: Team, values: Mapping[str, Any]) -> Team:
        self.teams.update(team, dict(values))
        self.session.flush()
        bus.publish(
            self.session,
            TeamUpdated(club_id=self.ctx.club_id, actor_id=self.ctx.actor.user_id, team_id=team.id),
        )
        return team

    def delete(self, team: Team) -> None:
        self.teams.soft_delete(team)  # admin only

    def restore(self, team: Team) -> None:
        self.teams.restore(team)  # admin only

    # ---- athletes: access -----------------------------------------------------------

    def athlete_scope(self) -> Select[Any]:
        stmt = select(Athlete).where(
            Athlete.club_id == self.ctx.club_id, Athlete.deleted_at.is_(None)
        )
        if not self.perms.can_read(CORE):
            return stmt.where(false())
        return scoped(stmt, self.ctx)

    def shared_columns(self) -> dict[str, frozenset[str]]:
        """Athlete id -> columns shared with the viewer by other member clubs."""
        out: dict[str, set[str]] = {}
        if self.is_admin:
            return {}
        for share in self.share.incoming():
            keys = set(share.field_keys)
            for a in self.share.athletes_of(share):
                out.setdefault(a.id, set()).update(keys)
        return {k: frozenset(v) for k, v in out.items()}

    def access(self, athlete_ids: Iterable[str]) -> dict[str, Access]:
        ids = set(athlete_ids)
        if not ids:
            return {}
        full = set(
            self.session.scalars(
                self.athlete_scope().where(Athlete.id.in_(ids)).with_only_columns(Athlete.id)
            )
        )
        shared = self.shared_columns()
        return {
            i: Access(i in full, frozenset() if i in full else shared.get(i, frozenset()))
            for i in ids
        }

    def display_name(self, athlete: Athlete, acc: Access) -> str:
        """Name as far as the viewer may see it (shared athletes: shared parts only)."""
        if acc.full or acc.shared & {"full_name", "name"}:
            return athlete.full_name
        parts = [
            athlete.last_name if "last_name" in acc.shared else None,
            athlete.first_name if "first_name" in acc.shared else None,
        ]
        return " ".join(p for p in parts if p) or "—"

    def pickable(
        self,
        team: Team,
        *,
        q: str = "",
        club: str = "",
        discipline: str = "",
        weight: str = "",
        age_group: str = "",
    ) -> list[Athlete]:
        """Athletes the viewer may add: visible ones plus shared ones with a name, not on
        the team yet. A shared athlete is asked only about the columns that are shared: a
        condition on another one leaves them out."""
        from app.modules.athletes.queries import in_age_groups
        from app.modules.athletes.service import AgeGroupService

        conds: list[ColumnElement[bool]] = []
        needed: list[frozenset[str]] = [frozenset(NAME_KEYS)]
        if club:
            conds.append(in_clubs([club]))
            needed.append(frozenset({"club"}))
        if discipline:
            conds.append(has_disciplines(expand_ids(self.session, self.ctx, [discipline])))
            needed.append(frozenset({"disciplines"}))
        if age_group:
            groups = AgeGroupService(self.session, self.ctx).groups()
            conds.append(in_age_groups([age_group], self.today, groups))
            needed.append(AGE_KEYS)
        q, wanted = q.strip(), weight.strip().casefold()
        if wanted:
            needed.append(frozenset({"weight_class"}))

        def load(*where: ColumnElement[bool], limit: int | None = None) -> list[Athlete]:
            on_team = select(TeamMember.athlete_id).where(
                TeamMember.team_id == team.id, TeamMember.deleted_at.is_(None)
            )
            stmt = select(Athlete).where(
                Athlete.club_id == self.ctx.club_id,
                Athlete.deleted_at.is_(None),
                Athlete.id.not_in(on_team),
                *conds,
                *where,
            )
            # The weight is compared here: SQLite does not fold the case of «кг».
            stmt = stmt.order_by(Athlete.sort_name, Athlete.id)
            stmt = stmt.limit(None if wanted else limit)
            return [
                a
                for a in self.session.scalars(stmt).unique()
                if wanted in (a.weight_class_target or "").casefold()
            ]

        visible = Athlete.id.in_(self.athlete_scope().with_only_columns(Athlete.id))
        own = load(visible, search(q), limit=PICKER_ROWS)  # an empty search is everybody
        found = [(a.sort_name, a) for a in own]
        shared = {k: v for k, v in self.shared_columns().items() if all(v & n for n in needed)}
        if shared:
            terms = words(q)
            for a in load(~visible, Athlete.id.in_(shared)):
                if not q or (terms and matches(terms, *_shared_names(a, shared[a.id]))):
                    name = self.display_name(a, Access(shared=shared[a.id]))
                    found.append((sort_key(name), a))
        found.sort(key=lambda row: (row[0], row[1].id))
        return [a for _name, a in found[:PICKER_ROWS]]

    # ---- members --------------------------------------------------------------------

    def _require_team_write(self, team: Team) -> None:
        self.get(team.id)  # visible
        self.perms.require(f"{TEAM}.create")

    def member(self, team: Team, member_id: str) -> TeamMember:
        m = self.members.get(member_id)
        if m.team_id != team.id:
            raise NotFound(f"TeamMember {member_id}")
        return m

    def member_rows(self, team: Team) -> list[TeamMember]:
        return list(
            self.members.list(
                self.members.query()
                .where(TeamMember.team_id == team.id)
                .order_by(TeamMember.created_at)
            )
        )

    def add_members(
        self, team: Team, athlete_ids: Sequence[str], role: str = MemberRole.ATHLETE.value
    ) -> list[TeamMember]:
        self._require_team_write(team)
        if role not in {r.value for r in MemberRole}:
            raise ValidationFailed({"role": "athletes.error.choice"})
        ids = list(dict.fromkeys(athlete_ids))
        if not ids:
            raise ValidationFailed({"athletes": "teams.error.no_athletes"})
        access = self.access(ids)
        if not all(access[i].visible for i in ids):
            raise PermissionDenied("athlete.core.read")
        existing = set(
            self.session.scalars(
                select(TeamMember.athlete_id).where(
                    TeamMember.team_id == team.id,
                    TeamMember.athlete_id.in_(ids),
                    TeamMember.deleted_at.is_(None),
                )
            )
        )
        regs: dict[str, Registration] = {}
        if team.tournament_id:
            for r in self.session.scalars(
                select(Registration)
                .where(
                    Registration.club_id == self.ctx.club_id,
                    Registration.tournament_id == team.tournament_id,
                    Registration.athlete_id.in_(ids),
                    Registration.deleted_at.is_(None),
                )
                .order_by(Registration.created_at)
            ):
                regs.setdefault(r.athlete_id, r)
        added = []
        for aid in ids:
            if aid in existing:
                continue
            reg = regs.get(aid)
            m = self.members.add(
                TeamMember(
                    team_id=team.id,
                    athlete_id=aid,
                    role=role,
                    status=MemberStatus.INVITED.value,
                    discipline_id=reg.discipline_id if reg else team.discipline_id,
                    weight_class=reg.weight_class if reg else None,
                    age_category=reg.age_category if reg else None,
                    travels=True,
                )
            )
            self.session.flush()
            bus.publish(
                self.session,
                TeamMemberAdded(
                    club_id=self.ctx.club_id,
                    actor_id=self.ctx.actor.user_id,
                    team_id=team.id,
                    member_id=m.id,
                    athlete_id=aid,
                ),
            )
            added.append(m)
        return added

    def clean_member(self, raw: Mapping[str, Any]) -> dict[str, Any]:
        c = Cleaner(raw, "teams")
        disciplines = {d.id for d in self.disciplines()}
        values = {
            "role": c.choice("role", [r.value for r in MemberRole], required=True),
            "status": c.choice("status", [s.value for s in MemberStatus], required=True),
            "discipline_id": c.choice("discipline_id", disciplines),
            "weight_class": c.text("weight_class", 60),
            "age_category": c.text("age_category", 60),
            "travels": c.flag("travels"),
            "needs_accommodation": c.flag("needs_accommodation"),
            "notes": c.long_text("notes", 1000),
        }
        c.done()
        return values

    def update_member(self, team: Team, member: TeamMember, raw: Mapping[str, Any]) -> Saved:
        self.get(team.id)
        if not self.access([member.athlete_id])[member.athlete_id].visible:
            raise NotFound(f"TeamMember {member.id}")
        decision = self.perms.require(f"{TEAM}.update", allow_propose=True)
        before = self.snapshot(member, MEMBER_FIELDS)
        values = self.clean_member({**before, **raw})
        changed = {k: jsonable(v) for k, v in values.items() if jsonable(v) != before.get(k)}
        if not changed:
            return Saved(member)
        if decision == Decision.PROPOSE:
            cr = ChangeRequestService(self.session, self.ctx).propose(
                "team_member",
                "update",
                changed,
                before={k: before.get(k) for k in changed},
                entity_id=member.id,
            )
            return Saved(None, cr)
        return Saved(self.apply_member_update(team, member, values))

    def apply_member_update(
        self, team: Team, member: TeamMember, values: Mapping[str, Any]
    ) -> TeamMember:
        self.members.update(member, dict(values))
        self.session.flush()
        bus.publish(
            self.session,
            TeamUpdated(club_id=self.ctx.club_id, actor_id=self.ctx.actor.user_id, team_id=team.id),
        )
        return member

    def remove_member(self, team: Team, member: TeamMember) -> None:
        self.get(team.id)
        self.members.soft_delete(member)  # admin only; coaches set the status instead

    # ---- staff ----------------------------------------------------------------------

    def staff(self, team: Team) -> list[TeamStaff]:
        order = {r.value: i for i, r in enumerate(StaffRole)}
        rows = list(
            self.staff_repo.list(
                self.staff_repo.query()
                .where(TeamStaff.team_id == team.id)
                .order_by(TeamStaff.created_at)
            )
        )
        rows.sort(key=lambda s: order.get(s.role, 99))
        return rows

    def staff_member(self, team: Team, staff_id: str) -> TeamStaff:
        s = self.staff_repo.get(staff_id)
        if s.team_id != team.id:
            raise NotFound(f"TeamStaff {staff_id}")
        return s

    def clean_staff(self, raw: Mapping[str, Any]) -> dict[str, Any]:
        c = Cleaner(raw, "teams")
        users = {u.id for u in self.staff_users()}
        values = {
            "user_id": c.choice("user_id", users),
            "name": c.text("name", 200),
            "role": c.choice("role", [r.value for r in StaffRole], required=True),
            "travels": c.flag("travels"),
            "phone": c.text("phone", 40),
            "notes": c.long_text("notes", 1000),
        }
        if not values["user_id"] and not values["name"]:
            c.error("name", "teams.error.staff_person")
        if values["user_id"]:
            values["name"] = None
        c.done()
        return values

    def add_staff(self, team: Team, raw: Mapping[str, Any]) -> TeamStaff:
        self._require_team_write(team)
        s = self.staff_repo.add(TeamStaff(team_id=team.id, **self.clean_staff(raw)))
        self.session.flush()
        return s

    def update_staff(self, team: Team, staff: TeamStaff, raw: Mapping[str, Any]) -> TeamStaff:
        self._require_team_write(team)
        before = self.snapshot(staff, ("user_id", "name", "role", "travels", "phone", "notes"))
        self.staff_repo.update(staff, self.clean_staff({**before, **raw}))
        self.session.flush()
        return staff

    def remove_staff(self, team: Team, staff: TeamStaff) -> None:
        self.get(team.id)
        self.staff_repo.soft_delete(staff)

    def staff_name(self, s: TeamStaff) -> str:
        return (s.user.display_name or s.user.username) if s.user else (s.name or "")

    # ---- legs -----------------------------------------------------------------------

    def leg_rows(self, team: Team) -> list[TeamLeg]:
        return list(
            self.legs.list(
                self.legs.query()
                .where(TeamLeg.team_id == team.id)
                .order_by(TeamLeg.sort_order, TeamLeg.starts_at.nulls_first(), TeamLeg.created_at)
            )
        )

    def leg(self, team: Team, leg_id: str) -> TeamLeg:
        leg = self.legs.get(leg_id)
        if leg.team_id != team.id:
            raise NotFound(f"TeamLeg {leg_id}")
        return leg

    def clean_leg(
        self, team: Team, raw: Mapping[str, Any]
    ) -> tuple[dict[str, Any], list[str], list[str]]:
        c = Cleaner(raw, "teams")
        values: dict[str, Any] = {
            "kind": c.choice("kind", [k.value for k in LegKind], required=True),
            "title": c.text("title", 200, required=True),
            "place": c.text("place", 300),
            "starts_at": _moment(c, "starts_at"),
            "ends_at": _moment(c, "ends_at"),
            "transport": c.choice("transport", [x.value for x in Transport])
            or Transport.NONE.value,
            "details": c.long_text("details", 1000),
            "map_url": c.text("map_url", 500),
        }
        url = values["map_url"]
        if url:
            parts = urlsplit(url)
            if parts.scheme not in ("http", "https") or not parts.netloc:
                c.error("map_url", "teams.error.url")
        if values["starts_at"] and values["ends_at"] and values["ends_at"] < values["starts_at"]:
            c.error("ends_at", "teams.error.ends_before_start")
        members = _ids(raw.get("member_ids"))
        staff = _ids(raw.get("staff_ids"))
        allowed_members = {m.id for m in self.member_rows(team)}
        allowed_staff = {s.id for s in self.staff(team)}
        if not set(members) <= allowed_members or not set(staff) <= allowed_staff:
            c.error("people", "athletes.error.choice")
        c.done()
        return values, members, staff

    def _bind(self, leg: TeamLeg, members: Sequence[str], staff: Sequence[str]) -> None:
        """Who goes on the leg. The rows are replaced at once, past the audit hook: the
        entry names the people before and after."""
        before = self.leg_people([leg])[leg.id]
        self.session.query(TeamLegPerson).filter(TeamLegPerson.leg_id == leg.id).delete()
        for mid in members:
            self.session.add(TeamLegPerson(leg_id=leg.id, member_id=mid))
        for sid in staff:
            self.session.add(TeamLegPerson(leg_id=leg.id, staff_id=sid))
        changes: dict[str, Any] = {}
        if sorted(before[0]) != sorted(members):
            changes["members"] = [sorted(before[0]), sorted(members)]
        if sorted(before[1]) != sorted(staff):
            changes["staff"] = [sorted(before[1]), sorted(staff)]
        if changes:
            record(self.session, "update", "team_leg", leg.id, changes=changes)

    def add_leg(self, team: Team, raw: Mapping[str, Any]) -> TeamLeg:
        self._require_team_write(team)
        values, members, staff = self.clean_leg(team, raw)
        last = self.session.scalar(
            select(func.max(TeamLeg.sort_order)).where(
                TeamLeg.team_id == team.id, TeamLeg.deleted_at.is_(None)
            )
        )
        leg = self.legs.add(TeamLeg(team_id=team.id, sort_order=(last or 0) + 1, **values))
        self.session.flush()
        self._bind(leg, members, staff)
        self.session.flush()
        return leg

    def update_leg(self, team: Team, leg: TeamLeg, raw: Mapping[str, Any]) -> TeamLeg:
        self._require_team_write(team)
        values, members, staff = self.clean_leg(team, raw)
        # The form only lists athletes the editor can see; keep the others on the leg.
        rows = {m.id: m.athlete_id for m in self.member_rows(team)}
        linked = set(
            self.session.scalars(
                select(TeamLegPerson.member_id).where(
                    TeamLegPerson.leg_id == leg.id, TeamLegPerson.member_id.is_not(None)
                )
            )
        )
        access = self.access(rows[m] for m in linked if m in rows)
        kept = [m for m in linked if m in rows and not access[rows[m]].visible]
        members = list(dict.fromkeys([*members, *kept]))
        self.legs.update(leg, values)
        self._bind(leg, members, staff)
        self.session.flush()
        return leg

    def patch_leg(self, team: Team, leg: TeamLeg, raw: Mapping[str, Any]) -> TeamLeg:
        """Partial update (API): fields and people lists that are not sent stay as they are."""
        current: dict[str, Any] = {
            k: getattr(leg, k)
            for k in ("kind", "title", "place", "transport", "details", "map_url")
        }
        for k in ("starts_at", "ends_at"):
            value = getattr(leg, k)
            current[k] = value.isoformat() if value else None
        members, staff = self.leg_people([leg])[leg.id]
        live_members = {m.id for m in self.member_rows(team)}
        live_staff = {s.id for s in self.staff(team)}
        current["member_ids"] = [m for m in members if m in live_members]
        current["staff_ids"] = [s for s in staff if s in live_staff]
        return self.update_leg(team, leg, {**current, **raw})

    def move_leg(self, team: Team, leg: TeamLeg, direction: int) -> None:
        self._require_team_write(team)
        legs = self.leg_rows(team)
        i = next(n for n, x in enumerate(legs) if x.id == leg.id)
        j = i + (1 if direction > 0 else -1)
        if 0 <= j < len(legs):
            legs[i], legs[j] = legs[j], legs[i]
        for n, x in enumerate(legs, 1):
            if x.sort_order != n:
                x.sort_order = n
        self.session.flush()

    def remove_leg(self, team: Team, leg: TeamLeg) -> None:
        self.get(team.id)
        self.legs.soft_delete(leg)

    def leg_people(self, legs: Sequence[TeamLeg]) -> dict[str, tuple[list[str], list[str]]]:
        ids = [x.id for x in legs]
        out: dict[str, tuple[list[str], list[str]]] = {i: ([], []) for i in ids}
        if not ids:
            return out
        for p in self.session.scalars(select(TeamLegPerson).where(TeamLegPerson.leg_id.in_(ids))):
            if p.member_id:
                out[p.leg_id][0].append(p.member_id)
            elif p.staff_id:
                out[p.leg_id][1].append(p.staff_id)
        return out

    # ---- rows for the page, CSV and print -------------------------------------------

    def _report_columns(self) -> dict[str, ReportColumn]:
        return {c.key: c for c in self.share.all_columns()}

    def roster(self, team: Team) -> Roster:
        members = self.member_rows(team)
        access = self.access(m.athlete_id for m in members)
        readable = {c.key for c in self.share.shareable_columns()}
        report = self._report_columns()
        athletes = {
            a.id: a
            for a in self.session.scalars(
                select(Athlete).where(Athlete.id.in_([m.athlete_id for m in members]))
            ).unique()
        }
        shown = [m for m in members if access[m.athlete_id].visible and m.athlete_id in athletes]
        hidden_ids = {m.athlete_id for m in members if m not in shown}

        def allowed(acc: Access, key: str) -> bool:
            if acc.full:
                return key in readable
            if key in ("last_name", "first_name"):
                return bool(acc.shared & {key, "full_name", "name"})
            return key in acc.shared

        # A column is shown when at least one visible row may fill it.
        athlete_cols = [
            k
            for k in ATHLETE_COLUMNS
            if k in report and any(allowed(access[m.athlete_id], k) for m in shown)
        ]
        if not shown:
            athlete_cols = [k for k in ("last_name", "first_name") if k in report]
        columns = [RosterColumn("no", "teams.col.no", "number")]
        for k in athlete_cols:
            if k == "phone":
                continue
            columns.append(RosterColumn(k, report[k].label_key, report[k].kind))
            if k == "birth_date":
                columns.append(RosterColumn("age", "teams.col.age", "number"))
        columns += [
            RosterColumn("discipline", "teams.col.discipline"),
            RosterColumn("weight_class", "teams.col.weight_class"),
            RosterColumn("age_category", "teams.col.age_category"),
            RosterColumn("role", "teams.col.role"),
            RosterColumn("status", "teams.col.status"),
            RosterColumn("travels", "teams.col.travels", "bool"),
            RosterColumn("needs_accommodation", "teams.col.accommodation", "bool"),
        ]
        if "phone" in athlete_cols:
            columns.append(RosterColumn("phone", report["phone"].label_key))
        rc = RunContext(self.session, self.ctx, self.t, self.today, perms=self.perms)
        visible = [athletes[m.athlete_id] for m in shown]
        for prep in self.share._prepares():
            rc.data.update(prep(self.session, self.ctx, visible))
        order = {MemberRole.ATHLETE.value: 0, MemberRole.RESERVE.value: 1}
        shown.sort(key=lambda m: (order.get(m.role, 2), athletes[m.athlete_id].sort_name))
        on_day = team.starts_on or self.today
        rows: list[RosterRow] = []
        for n, m in enumerate(shown, 1):
            a = athletes[m.athlete_id]
            acc = access[m.athlete_id]
            cells: dict[str, Any] = {"no": n}
            for k in athlete_cols:
                cells[k] = report[k].value(a, rc) if allowed(acc, k) else None
            if "birth_date" in athlete_cols:
                cells["age"] = age_on(a.birth_date, on_day) if cells.get("birth_date") else None
            cells.update(
                {
                    "discipline": m.discipline.name if m.discipline else None,
                    "weight_class": m.weight_class,
                    "age_category": m.age_category,
                    "role": self.t.gettext(f"teams.member_role.{m.role}"),
                    "status": self.t.gettext(f"teams.member_status.{m.status}"),
                    "travels": m.travels,
                    "needs_accommodation": m.needs_accommodation,
                }
            )
            parts = [cells.get("last_name"), cells.get("first_name")]
            if not any(parts) and acc.shared & {"full_name", "name"}:
                parts = [a.full_name]
            name = " ".join(str(x) for x in parts if x)
            rows.append(RosterRow(m, a, name or "—", cells))
        return Roster(columns, rows, len(hidden_ids), hidden_ids)

    def roster_text(self, team: Team) -> str:
        """Plain text for messengers: one line per athlete."""
        r = self.roster(team)
        lines = [team.name]
        if team.starts_on:
            lines.append(
                period_text(team.starts_on, team.ends_on)
                + (f", {team.destination}" if team.destination else "")
            )
        for row in r.rows:
            extra = " · ".join(
                x for x in (row.cells.get("weight_class"), row.cells.get("status")) if x
            )
            lines.append(f"{row.cells['no']}. {row.name}" + (f" ({extra})" if extra else ""))
        if r.hidden:
            lines.append(self.t.ngettext("teams.hidden", r.hidden))
        return "\n".join(lines)

    def staff_rows(self, team: Team) -> list[dict[str, Any]]:
        return [
            {
                "id": s.id,
                "role": self.t.gettext(f"teams.staff_role.{s.role}"),
                "name": self.staff_name(s),
                "travels": s.travels,
                "phone": s.phone,
                "notes": s.notes,
            }
            for s in self.staff(team)
        ]

    def leg_view(self, team: Team, roster: Roster | None = None) -> list[dict[str, Any]]:
        roster = roster or self.roster(team)
        names = {r.member.id: r.name for r in roster.rows}
        hidden_members = {m.id for m in self.member_rows(team) if m.athlete_id in roster.hidden_ids}
        staff_names = {s.id: self.staff_name(s) for s in self.staff(team)}
        legs = self.leg_rows(team)
        people = self.leg_people(legs)
        out = []
        for leg in legs:
            mids, sids = people[leg.id]
            who = [staff_names[s] for s in sids if s in staff_names] + [
                names[m] for m in mids if m in names
            ]
            hidden = sum(1 for m in mids if m in hidden_members)
            out.append(
                {
                    "leg": leg,
                    "kind": self.t.gettext(f"teams.leg_kind.{leg.kind}"),
                    "transport": self.t.gettext(f"teams.transport.{leg.transport}")
                    if leg.transport != Transport.NONE.value
                    else "",
                    "when": _when(leg.starts_at, leg.ends_at),
                    "who": who,
                    "hidden": hidden,
                    "everyone": not mids and not sids,
                    "member_ids": mids,
                    "staff_ids": sids,
                }
            )
        return out

    def audit_output(
        self, team: Team, action: str, sections: Sequence[str], roster: Roster
    ) -> None:
        record(
            self.session,
            action,
            "team",
            team.id,
            summary=(
                f"sections={','.join(sections)} athletes={len(roster.rows)} hidden={roster.hidden} "
                f"columns={','.join(c.key for c in roster.columns)}"
            )[:300],
        )
        count_export(self.session, len(roster.rows))


def _ids(value: Any) -> list[str]:
    if value is None or value == "":
        return []
    if isinstance(value, str):
        return [v for v in value.split(",") if v]
    return [str(v) for v in value if v]


def _moment(c: Cleaner, name: str) -> datetime | None:
    value = str(c.raw.get(name) or "").strip()
    if not value:
        return None
    try:
        return datetime.fromisoformat(value[:16]).replace(second=0, microsecond=0, tzinfo=None)
    except ValueError:
        c.error(name, "athletes.error.date")
        return None


def period_text(start: date | None, end: date | None) -> str:
    if start is None:
        return ""
    text = start.strftime("%d.%m.%Y")
    if end and end != start:
        text += f" \u2013 {end.strftime('%d.%m.%Y')}"
    return text


def _when(start: datetime | None, end: datetime | None) -> str:
    if start is None:
        return ""
    text = start.strftime("%d.%m.%Y %H:%M")
    if end:
        same_day = end.date() == start.date()
        text += " \u2013 " + end.strftime("%H:%M" if same_day else "%d.%m.%Y %H:%M")
    return text
