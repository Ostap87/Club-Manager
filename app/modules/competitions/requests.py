"""Requests to take part in a tournament: "I want to take part" from the personal cabinet,
the answer of the staff. A request enters nobody: approving it goes through
``RegistrationService`` with its own checks, and that only puts the athlete on the club's
list; entering with the organiser stays the club's work outside the application."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field
from datetime import date, timedelta
from typing import Any, cast

from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.core.clock import club_timezone
from app.core.context import Actor, ClubContext
from app.core.db import begin_write, lately, savepoint, utcnow
from app.core.errors import ValidationFailed
from app.core.events.bus import bus
from app.core.models import STAFF_ROLES, Role, User, UserClub
from app.core.modules.registry import ModuleAccess
from app.core.rbac.permissions import Decision
from app.core.rbac.service import PermissionDenied, PermissionService
from app.core.tenancy import NotFound, TenantRepository
from app.core.ui import blocked_request
from app.modules.athletes.models import Athlete, AthleteStatus
from app.modules.athletes.queries import scoped
from app.modules.competitions.cabinet import entering_closed, followed_clubs, shown_to
from app.modules.competitions.models import (
    Registration,
    RegistrationStatus,
    Tournament,
    TournamentRequest,
)
from app.modules.competitions.service import (
    RESULTS,
    TOURNAMENT,
    RegistrationService,
    TournamentRequested,
    settle_request,
)
from app.modules.portal.minors import MinorMarks, sent_by_minor
from app.modules.portal.models import ACCEPTED, DECLINED, PENDING, WITHDRAWN

MODULE = "competitions"
NOTE_MAX = 300
DAILY_LIMIT = 20  # requests one account may send in a day
# What the staff may say about the entry while approving.
ENTRY_FIELDS = ("discipline_id", "weight_class", "age_category")


class RequestRepository(TenantRepository[TournamentRequest]):
    model = TournamentRequest


def _entry(session: Session, r: TournamentRequest) -> Registration | None:
    """A live entry of the athlete for the tournament, in any discipline."""
    return session.scalars(
        select(Registration)
        .where(
            Registration.club_id == r.club_id,
            Registration.athlete_id == r.athlete_id,
            Registration.tournament_id == r.tournament_id,
            Registration.deleted_at.is_(None),
            Registration.status != RegistrationStatus.WITHDRAWN.value,
        )
        .order_by(Registration.created_at, Registration.id)
    ).first()


def problem(t: Tournament, athlete: Athlete, today: date) -> str | None:
    """Why nobody can be entered by a request any more (a locale key)."""
    if t.deleted_at is not None:
        return "competitions.request.error.cancelled"
    if t.starts_on <= today:
        return "competitions.request.error.started"
    if athlete.status == AthleteStatus.LEFT.value:
        return "competitions.request.error.left"
    if not shown_to(t, athlete):
        return "competitions.request.error.hidden"
    return None


class CabinetRequests:
    """The family's side. The caller has checked the ownership of the athlete."""

    def __init__(self, session: Session, ctx: ClubContext) -> None:
        self.session = session
        self.ctx = ctx
        self.repo = RequestRepository(session, ctx)

    def _pending(self, athlete_id: str, tournament_id: str) -> TournamentRequest | None:
        stmt = (
            self.repo.query()
            .where(
                TournamentRequest.athlete_id == athlete_id,
                TournamentRequest.tournament_id == tournament_id,
                TournamentRequest.status == PENDING,
            )
            .with_for_update()
            .execution_options(populate_existing=True)
        )
        return cast("TournamentRequest | None", self.session.scalars(stmt).first())

    def send(self, athlete: Athlete, tournament_id: str, note: Any) -> TournamentRequest:
        begin_write(self.session)
        t = self.session.scalar(
            select(Tournament)
            .where(Tournament.club_id == self.ctx.club_id, Tournament.id == tournament_id)
            .execution_options(populate_existing=True)
        )
        # What the cabinet does not show does not exist for it.
        if t is None or not shown_to(t, athlete, followed_clubs(self.session, self.ctx)):
            raise NotFound(f"Tournament {tournament_id}")
        if athlete.status == AthleteStatus.LEFT.value:
            raise ValidationFailed({"_": "competitions.request.error.left"})
        today = self.ctx.today()
        if t.starts_on <= today:
            raise ValidationFailed({"_": "competitions.request.error.started"})
        if entering_closed(t, today):
            raise ValidationFailed({"_": "competitions.request.error.closed"})
        text = " ".join(str(note or "").split())
        if len(text) > NOTE_MAX:
            raise ValidationFailed({"note": "athletes.error.too_long"})
        row = TournamentRequest(
            club_id=self.ctx.club_id,
            athlete_id=athlete.id,
            tournament_id=t.id,
            note=text or None,
            status=PENDING,
            author_name=(self.ctx.actor.display_name or "")[:200],
        )
        if _entry(self.session, row) is not None:
            raise ValidationFailed({"_": "competitions.request.error.entered"})
        sent = self.session.scalar(
            select(func.count(TournamentRequest.id)).where(
                TournamentRequest.club_id == self.ctx.club_id,
                TournamentRequest.created_by == self.ctx.actor.user_id,
                lately(TournamentRequest.created_at, timedelta(days=1), utcnow()),
            )
        )
        if int(sent or 0) >= DAILY_LIMIT:
            raise ValidationFailed({"_": "competitions.request.error.limit"})
        try:
            with savepoint(self.session):
                self.repo.add(row)
                self.session.flush()
        except IntegrityError as exc:  # one waits already (the other parent, a double tap)
            raise ValidationFailed({"_": "competitions.request.error.again"}) from exc
        bus.publish(
            self.session,
            TournamentRequested(
                club_id=self.ctx.club_id, actor_id=self.ctx.actor.user_id, request_id=row.id
            ),
        )
        return row

    def withdraw(self, athlete: Athlete, tournament_id: str) -> bool:
        """Take the waiting request back; False when there is none (decided already)."""
        begin_write(self.session)
        row = self._pending(athlete.id, tournament_id)
        if row is None:
            return False
        self.repo.update(row, {"status": WITHDRAWN})
        self.session.flush()
        return True


@dataclass(frozen=True)
class Asked:
    request: TournamentRequest
    athlete: Athlete
    tournament: Tournament
    # Why it cannot be approved now (a locale key); it can still be declined.
    problem: str | None
    marks: MinorMarks | None = field(default=None, repr=False, compare=False)  # of the list

    @property
    def by_minor(self) -> bool:
        """Sent by the athlete's own account while under 18 (``portal.minors``)."""
        return self.marks.has(self.request) if self.marks else sent_by_minor(self.request)


class StaffRequests:
    """The staff's side: those who may change tournaments, about the athletes they see.
    Putting an athlete on the list also needs the right to enter athletes."""

    def __init__(self, session: Session, ctx: ClubContext, perms: PermissionService) -> None:
        self.session = session
        self.ctx = ctx
        self.perms = perms

    def allowed(self) -> bool:
        return self.perms.decision(f"{TOURNAMENT}.update") == Decision.ALLOW

    def can_enter(self) -> bool:
        return all(
            self.perms.decision(f"{RESULTS}.{action}") == Decision.ALLOW
            for action in ("create", "update")
        )

    def require(self) -> None:
        if not self.allowed():
            raise PermissionDenied(f"{TOURNAMENT}.update")

    def _query(self) -> Any:
        stmt: Any = (
            select(TournamentRequest, Athlete, Tournament)
            .join(Athlete, Athlete.id == TournamentRequest.athlete_id)
            .join(Tournament, Tournament.id == TournamentRequest.tournament_id)
            .where(
                TournamentRequest.club_id == self.ctx.club_id,
                TournamentRequest.deleted_at.is_(None),
                Athlete.club_id == self.ctx.club_id,
                Athlete.deleted_at.is_(None),
            )
        )
        return scoped(stmt, self.ctx)

    def _asked(self, row: Any, marks: MinorMarks | None = None) -> Asked:
        r, a, t = row
        return Asked(r, a, t, problem(t, a, self.ctx.today()), marks)

    def waiting(
        self, *, tournament_id: str | None = None, request_id: str | None = None
    ) -> list[Asked]:
        """The requests to answer, the nearest tournament first; none without the right.
        One about a tournament that was cancelled or has begun waits for nobody."""
        if not self.allowed():
            return []
        entered = (
            select(Registration.id)
            .where(
                Registration.club_id == self.ctx.club_id,
                Registration.athlete_id == TournamentRequest.athlete_id,
                Registration.tournament_id == TournamentRequest.tournament_id,
                Registration.deleted_at.is_(None),
                Registration.status != RegistrationStatus.WITHDRAWN.value,
            )
            .exists()
        )
        stmt = self._query().where(
            TournamentRequest.status == PENDING,
            Tournament.deleted_at.is_(None),
            Tournament.starts_on > self.ctx.today(),
            ~entered,
        )
        if tournament_id is not None:
            stmt = stmt.where(Tournament.id == tournament_id)
        if request_id is not None:
            stmt = stmt.where(TournamentRequest.id == request_id)
        rows = self.session.execute(
            stmt.order_by(Tournament.starts_on, TournamentRequest.created_at, TournamentRequest.id)
        ).all()
        marks = MinorMarks(row[0] for row in rows)
        return [self._asked(row, marks) for row in rows]

    def _hold(self, request_id: str) -> Asked:
        """The request as it is now, kept from being answered or taken back by somebody
        else meanwhile."""
        self.require()
        begin_write(self.session)
        row = self.session.execute(
            self._query()
            .where(TournamentRequest.id == request_id)
            .with_for_update(of=TournamentRequest)
            .execution_options(populate_existing=True)
        ).first()
        if row is None:
            raise NotFound(f"TournamentRequest {request_id}")
        found = self._asked(row)
        if found.request.status != PENDING:
            raise ValidationFailed({"_": "competitions.request.error.done"})
        return found

    def approve(self, request_id: str, raw: Mapping[str, Any]) -> Registration:
        """Put the athlete on the club's list; the entry answers the request
        (``RegistrationService.answer_request``)."""
        self.require()
        if not self.can_enter():
            raise PermissionDenied(f"{RESULTS}.create")
        found = self._hold(request_id)
        already = _entry(self.session, found.request)
        if already is not None:  # entered meanwhile: nothing to add, the request is answered
            settle_request(
                self.session,
                self.ctx,
                found.request,
                status=ACCEPTED,
                registration_id=already.id,
            )
            return already
        if found.problem is not None:
            raise ValidationFailed({"_": found.problem})
        svc = RegistrationService(self.session, self.ctx, self.perms)
        said = {k: raw.get(k) for k in ENTRY_FIELDS if raw.get(k)}
        values = {
            **said,
            "tournament_id": found.tournament.id,
            "status": RegistrationStatus.REGISTERED.value,
        }
        # Taken off the list before, in the same discipline: the entry stands again.
        off = next(
            (
                r
                for r in svc.for_athlete(found.athlete)
                if r.tournament_id == found.tournament.id
                and r.discipline_id == (said.get("discipline_id") or None)
            ),
            None,
        )
        if off is not None:
            saved = svc.update(off, {**svc.snapshot(off), **values})
        else:
            saved = svc.create(found.athlete, values)
        assert saved.record is not None  # ``can_enter``: written, not proposed
        return saved.record

    def decline(self, request_id: str, note: Any) -> TournamentRequest:
        """Say why not; the family reads it in the cabinet."""
        row = self._hold(request_id).request
        text = " ".join(str(note or "").split())
        if not text or len(text) > NOTE_MAX:
            key = "athletes.error.too_long" if text else "competitions.request.error.note"
            raise ValidationFailed({"decision_note": key})
        settle_request(self.session, self.ctx, row, status=DECLINED, decision_note=text)
        return row


def deciders(session: Session, row: TournamentRequest) -> list[str]:
    """Ids of the active staff who find the request waiting for them now, each asked with
    their own rights and member clubs: whom to tell about it."""
    people = session.execute(
        select(User.id, User.display_name, UserClub.role)
        .join(UserClub, UserClub.user_id == User.id)
        .where(
            UserClub.club_id == row.club_id,
            UserClub.role.in_(STAFF_ROLES),
            User.deleted_at.is_(None),
            User.is_active.is_(True),
        )
        .order_by(User.id)
    ).all()
    access = ModuleAccess(session, row.club_id)
    zone = club_timezone(session, row.club_id)
    found = []
    for user_id, name, role in people:
        actor = Actor(user_id, name, row.club_id, Role(role))
        if not access.is_enabled(MODULE, actor.role):
            continue
        if blocked_request(session, actor, MODULE, "/tournaments"):
            continue  # the administrator hid the tournaments from this coach
        ctx = ClubContext(row.club_id, actor, zone=zone)
        if StaffRequests(session, ctx, PermissionService(session, actor)).waiting(
            request_id=row.id
        ):
            found.append(user_id)
    return found
