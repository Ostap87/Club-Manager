"""Relationships between athletes: a father trains in one group, his child in another, and
each sees the other in the profile.

The way of a relation: somebody says in the cabinet who the other person is and shows a QR
code; the other side reads it, sees who asks and as whom, and agrees or refuses; then the
staff of one of them confirms. Until that moment nobody is shown anything and no access is
given. The staff may also write a relation down themselves.

**Who confirms.** Brothers, sisters and other relatives: a coach of one of the two, also one
who may only propose changes of athletes. A parent or a guardian: whoever may change
athletes and, when it opens a cabinet, manage cabinets (the head coach); or, when the club
chose so (``options.PARENTS_BY``), an administrator alone, who has seen the documents.
``StaffFamily._refused`` is the one place that says it.

**The access.** A confirmed relation of a parent (a guardian) and a child under 18 gives the
parent's own account the child's cabinet: an ordinary ``portal_link`` of a parent, so
everything that knows about parents works as it is, and it ends on the 18th birthday as any
other. The relation remembers the link it made (``access_link_id``) and takes away that one
only: an access the staff gave by hand is the staff's to close. ``sync_access`` is the one
place that gives and takes; it runs when a relation changes and when an athlete's own
account appears or goes (``portal.link``)."""

from __future__ import annotations

import hashlib
import re
import secrets
from collections.abc import Iterable, Sequence
from dataclasses import dataclass, replace
from datetime import date, timedelta
from functools import cached_property
from typing import cast

from sqlalchemy import func, or_, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session
from sqlalchemy.sql.elements import ColumnElement

from app.core.clock import club_context, club_timezone
from app.core.context import Actor, ClubContext
from app.core.db import begin_write, get_db, lately, savepoint, utcnow
from app.core.errors import ValidationFailed
from app.core.events.bus import bus
from app.core.invitations.service import aware
from app.core.models import STAFF_ROLES, Role, User, UserClub
from app.core.modules.registry import ModuleAccess
from app.core.rbac.permissions import Decision
from app.core.rbac.service import PermissionDenied, PermissionService
from app.core.tenancy import NotFound, TenantRepository
from app.core.ui import blocked_request
from app.modules.athletes.models import Athlete, AthleteStatus
from app.modules.athletes.queries import scoped
from app.modules.athletes.service import CORE, AthleteDeleted, AthleteRestored, AthleteUpdated
from app.modules.family import options, rules
from app.modules.family.events import FamilyAsked, FamilyDecided, FamilyInvited
from app.modules.family.models import (
    AGREED,
    CONFIRMED,
    DECLINED,
    ENDED,
    LIVE,
    OPEN,
    REFUSED,
    REPLACED,
    WAITING,
    WITHDRAWN,
    FamilyInvite,
    FamilyRelation,
    pair_of,
)
from app.modules.portal.models import PortalLink
from app.modules.portal.service import Mine, PortalService, can_manage, sync_cabinet_role

MODULE = "family"
EDIT = f"{CORE}.update"
CODE_LIVES = timedelta(minutes=10)
DAILY_LIMIT = 30  # codes one account may make in a day
JOIN_PATH = "/my/family/join/"
_TOKEN = re.compile(r"[A-Za-z0-9_-]{43}")


def hash_token(token: str) -> str:
    return hashlib.sha256(token.encode("ascii")).hexdigest()


def token_of(code: str) -> str | None:
    """The token of what a camera has read: the address in the QR code. The address of
    another installation is not looked at: only its last part matters, and it is unknown
    here. None: some other code (the one for the entrance, an advertisement)."""
    _, found, tail = str(code or "").strip().partition(JOIN_PATH)
    token = tail.rstrip("/")
    return token if found and _TOKEN.fullmatch(token) else None


class _Invites(TenantRepository[FamilyInvite]):
    model = FamilyInvite


class _Relations(TenantRepository[FamilyRelation]):
    model = FamilyRelation


@dataclass(frozen=True)
class Relative:
    """A relation as one of the two athletes sees it."""

    relation: FamilyRelation
    athlete: Athlete  # whose list it is
    other: Athlete

    @property
    def parental(self) -> bool:
        return self.relation.kind in rules.PARENTAL

    @property
    def child(self) -> Athlete:
        """Of a parent's relation: the child."""
        mine = self.relation.athlete_id == self.athlete.id
        return self.athlete if mine else self.other

    @property
    def parent(self) -> Athlete:
        mine = self.relation.athlete_id == self.athlete.id
        return self.other if mine else self.athlete

    @property
    def word(self) -> str:
        """Who the other one is to ``athlete`` (a message key)."""
        return rules.word(
            self.relation.kind,
            of_child=self.parental and self.child.id == self.other.id,
            sex=self.other.sex,
        )


def _relatives(
    session: Session, club_id: str, athlete_ids: Iterable[str], statuses: Sequence[str]
) -> list[Relative]:
    """The relations of these athletes, both people still in the database of the club."""
    ids = set(athlete_ids)
    if not ids:
        return []
    rows = session.scalars(
        select(FamilyRelation)
        .where(
            FamilyRelation.club_id == club_id,
            FamilyRelation.deleted_at.is_(None),
            FamilyRelation.status.in_(statuses),
            or_(FamilyRelation.athlete_id.in_(ids), FamilyRelation.other_id.in_(ids)),
        )
        .order_by(FamilyRelation.created_at, FamilyRelation.id)
    ).all()
    if not rows:  # most athletes: nobody to look for
        return []
    wanted = {i for r in rows for i in (r.athlete_id, r.other_id)}
    people = {
        a.id: a
        for a in session.scalars(
            select(Athlete).where(
                Athlete.club_id == club_id, Athlete.deleted_at.is_(None), Athlete.id.in_(wanted)
            )
        )
    }
    out = []
    for r in rows:
        one, two = people.get(r.athlete_id), people.get(r.other_id)
        if one is None or two is None:
            continue  # one of them is in the trash: it comes back with the card
        if one.id in ids:
            out.append(Relative(r, one, two))
        if two.id in ids:
            out.append(Relative(r, two, one))
    return out


def relatives(session: Session, club_id: str, athlete: Athlete) -> list[Relative]:
    """The confirmed family of the athlete, for the pages of the family and of the staff."""
    return _relatives(session, club_id, [athlete.id], (CONFIRMED,))


def _live_pair(session: Session, club_id: str, one: str, two: str) -> bool:
    found = session.scalar(
        select(FamilyRelation.id)
        .where(
            FamilyRelation.club_id == club_id,
            FamilyRelation.pair == pair_of(one, two),
            FamilyRelation.status.in_(LIVE),
            FamilyRelation.deleted_at.is_(None),
        )
        .limit(1)
    )
    return found is not None


def _sides(choice: str, asker: Athlete, other: Athlete) -> tuple[Athlete, Athlete]:
    """(child, parent) of "``other`` is my ``choice``"."""
    return (other, asker) if choice in rules.DOWNWARD else (asker, other)


def _problem(
    session: Session, ctx: ClubContext, choice: str, asker: Athlete, other: Athlete
) -> str | None:
    if choice not in rules.CHOICES:
        return "family.error.choice"
    if asker.id == other.id:
        return "family.error.same"
    if AthleteStatus.LEFT.value in (asker.status, other.status):
        return "family.error.left"
    if _live_pair(session, ctx.club_id, asker.id, other.id):
        return "family.error.exists"
    child, parent = _sides(choice, asker, other)
    return rules.problem(rules.kind_of(choice, asker), child, parent, ctx.today())


def _add(
    session: Session,
    ctx: ClubContext,
    choice: str,
    asker: Athlete,
    other: Athlete,
    **values: object,
) -> FamilyRelation:
    child, parent = _sides(choice, asker, other)
    row = FamilyRelation(
        athlete_id=child.id,
        other_id=parent.id,
        kind=rules.kind_of(choice, asker),
        pair=pair_of(child.id, parent.id),
        **values,
    )
    try:
        with savepoint(session):
            _Relations(session, ctx).add(row)
            session.flush()
    except IntegrityError as exc:  # the same two at the same moment
        raise ValidationFailed({"_": "family.error.exists"}) from exc
    return row


# ---- the access to the child's cabinet ------------------------------------------------------


def _live_links(session: Session, club_id: str, **by: str) -> list[PortalLink]:
    stmt = select(PortalLink).where(
        PortalLink.club_id == club_id,
        PortalLink.deleted_at.is_(None),
        PortalLink.ended_at.is_(None),
        PortalLink.user_id.in_(select(User.id).where(User.deleted_at.is_(None))),
    )
    for column, value in by.items():
        stmt = stmt.where(getattr(PortalLink, column) == value)
    return list(session.scalars(stmt.order_by(PortalLink.created_at)))


def _hold_parent(session: Session, athlete_id: str) -> None:
    """One at a time over the relations of a parent: a confirmation, an end and an own
    account that comes or goes would each miss what the other has not committed yet.
    Always taken before a relation is locked. On SQLite the write lock does this."""
    session.execute(
        select(Athlete.id).where(Athlete.id == athlete_id).with_for_update(key_share=True)
    )


def sync_access(session: Session, ctx: ClubContext, row: FamilyRelation) -> None:
    """Give the parent's own account the child's cabinet, or take it away, by what the
    relation and the two cards are now. ``access_allowed`` is the staff's word on it: an
    access they closed stays closed, also for another account of the same parent. A
    parent in the trash has no access. Does not commit."""
    if row.kind not in rules.PARENTAL:
        return
    _hold_parent(session, row.other_id)
    child = session.get(Athlete, row.athlete_id)
    parent = session.get(Athlete, row.other_id)
    if child is None or parent is None:
        return
    given = session.get(PortalLink, row.access_link_id) if row.access_link_id else None
    if given is not None and (given.ended_at is not None or given.deleted_at is not None):
        given = row.access_link_id = None
    links = _live_links(session, ctx.club_id, athlete_id=row.other_id, relation="self")
    own = links[0] if links else None
    if row.status != CONFIRMED or parent.deleted_at is not None or not row.access_allowed:
        own = None
    if given is not None:
        if own is not None and own.user_id == given.user_id:
            return
        allowed = row.access_allowed
        PortalService(session, ctx).end_link(child, given.id)
        row.access_link_id = None
        row.access_allowed = allowed  # ended by the program, not by the staff's hand
    if own is None or child.deleted_at is not None or rules.is_adult(child, ctx.today()):
        return
    if not ModuleAccess(session, ctx.club_id).is_enabled(MODULE):
        return  # switched off: nothing new is given; what has to end, ended above
    if _live_links(session, ctx.club_id, athlete_id=child.id, user_id=own.user_id):
        return  # the parent has it already, by the staff's own hand
    link = PortalLink(
        club_id=ctx.club_id, user_id=own.user_id, athlete_id=child.id, relation="parent"
    )
    try:
        with savepoint(session):
            session.add(link)
            session.flush()
    except IntegrityError:  # given by the staff at this very moment
        return
    row.access_link_id = link.id
    sync_cabinet_role(session, ctx.club_id, own.user_id)


def _parental(session: Session, club_id: str, *where: ColumnElement[bool]) -> list[FamilyRelation]:
    """Confirmed relations of a parent and a child, as they are now."""
    stmt = (
        select(FamilyRelation)
        .where(
            FamilyRelation.club_id == club_id,
            FamilyRelation.kind.in_(rules.PARENTAL),
            FamilyRelation.status == CONFIRMED,
            FamilyRelation.deleted_at.is_(None),
            *where,
        )
        .order_by(FamilyRelation.other_id, FamilyRelation.id)
        .execution_options(populate_existing=True)
    )
    return list(session.scalars(stmt))


def link_changed(session: Session, ctx: ClubContext, link: PortalLink) -> None:
    """``portal.link``: an account got a cabinet or lost it. With a parent's own account
    the cabinets of the children come and go. A child's cabinet that the staff closed or
    opened for the parent by hand is their word on the relation too."""
    begin_write(session)  # before the card, as everybody who takes both
    if link.relation == "self":
        _hold_parent(session, link.athlete_id)
        for row in _parental(session, ctx.club_id, FamilyRelation.other_id == link.athlete_id):
            sync_access(session, ctx, row)
        return
    parents = select(PortalLink.athlete_id).where(
        PortalLink.club_id == ctx.club_id,
        PortalLink.user_id == link.user_id,
        PortalLink.relation == "self",
        PortalLink.ended_at.is_(None),  # an account that was the parent's own is not one now
        PortalLink.deleted_at.is_(None),
    )
    for row in _parental(
        session,
        ctx.club_id,
        FamilyRelation.athlete_id == link.athlete_id,
        FamilyRelation.other_id.in_(parents),
    ):
        row.access_allowed = link.ended_at is None


def _on_card(evt: AthleteDeleted | AthleteRestored | AthleteUpdated) -> None:
    """A card went to the trash or came back, or its birth date was corrected."""
    if isinstance(evt, AthleteUpdated) and "birth_date" not in evt.fields:
        return
    with get_db().session() as session:
        begin_write(session)
        actor = Actor(evt.actor_id, None, evt.club_id, Role.ADMIN)
        ctx = club_context(session, evt.club_id, actor)
        either = or_(
            FamilyRelation.other_id == evt.athlete_id, FamilyRelation.athlete_id == evt.athlete_id
        )
        for parent_id in {r.other_id: None for r in _parental(session, evt.club_id, either)}:
            _hold_parent(session, parent_id)
        for row in _parental(session, evt.club_id, either):
            sync_access(session, ctx, row)
        session.commit()


def on_startup() -> None:
    bus.subscribe(AthleteDeleted, _on_card)
    bus.subscribe(AthleteRestored, _on_card)
    bus.subscribe(AthleteUpdated, _on_card)


def _close(session: Session, ctx: ClubContext, row: FamilyRelation, status: str) -> None:
    """The relation is over, with the access that came from it. Does not commit."""
    was = row.status
    row.status = status
    if status == ENDED:
        row.ended_at = utcnow()
    session.flush()
    sync_access(session, ctx, row)
    session.flush()
    if was == CONFIRMED or status == DECLINED:
        _tell(session, ctx, row)


def _tell(session: Session, ctx: ClubContext, row: FamilyRelation) -> None:
    bus.publish(
        session,
        FamilyDecided(
            club_id=ctx.club_id,
            actor_id=ctx.actor.user_id,
            relation_id=row.id,
            status=row.status,
        ),
    )


# ---- the cabinets -----------------------------------------------------------------------------


@dataclass(frozen=True)
class Offer:
    """What the other side sees of a code: who asks, as whom, and which of the account's
    own athletes the answer can be about."""

    invite: FamilyInvite
    asker: Athlete
    fits: tuple[Athlete, ...]
    # Why nobody of the account fits (a message key).
    problem: str | None

    def word_of_asker(self) -> str:
        """Who the asker would be to the person who answers (a message key)."""
        kind = rules.kind_of(self.invite.choice, self.asker)
        downward = self.invite.choice in rules.DOWNWARD
        return rules.word(kind, of_child=not downward, sex=self.asker.sex)

    def word_of(self, athlete: Athlete) -> str:
        """Who ``athlete``, one of ``fits``, would be to the asker (a message key)."""
        kind = rules.kind_of(self.invite.choice, self.asker)
        return rules.word(kind, of_child=self.invite.choice in rules.DOWNWARD, sex=athlete.sex)


class CabinetFamily:
    """The family's side; whatever it is asked about is checked to be the account's own."""

    def __init__(self, session: Session, ctx: ClubContext) -> None:
        self.session = session
        self.ctx = ctx
        self.invites = _Invites(session, ctx)
        self.repo = _Relations(session, ctx)
        self.today = ctx.today()

    def _mine(self) -> list[Mine]:
        return PortalService(self.session, self.ctx).mine(self.today)

    def my(self, athlete_id: str) -> Mine:
        return PortalService(self.session, self.ctx).my_athlete(athlete_id, self.today)

    def family(self, athlete: Athlete) -> list[Relative]:
        """The confirmed ones and those that wait for the staff."""
        return _relatives(self.session, self.ctx.club_id, [athlete.id], LIVE)

    def choices(self, mine: Mine) -> tuple[str, ...]:
        """Who the other person can be called: a child only by the parent's own account."""
        found = rules.choices_for(mine.athlete, self.today)
        if mine.link.relation != "self":
            return tuple(c for c in found if c not in rules.DOWNWARD)
        return found

    def may_end(self, mine: Mine, r: Relative) -> bool:
        """A request that waits: either side. A confirmed parent: the parent, or a child of
        age; somebody else who has the child's cabinet, and a child under 18, would take
        the parent's access away, so they ask the staff. A brother, a relative: anybody."""
        if r.relation.status == WAITING or not r.parental:
            return True
        if mine.link.relation != "self":
            return False
        return r.parent.id == mine.athlete.id or rules.is_adult(mine.athlete, self.today)

    # ---- the code ----

    def invite(self, athlete_id: str, choice: str) -> tuple[FamilyInvite, str]:
        """A new code and its token; an older one of this athlete stops working."""
        begin_write(self.session)
        mine = self.my(athlete_id)
        if mine.athlete.status == AthleteStatus.LEFT.value:
            raise ValidationFailed({"_": "family.error.left"})
        if choice not in self.choices(mine):
            raise ValidationFailed({"choice": "family.error.choice"})
        made = self.session.scalar(
            select(func.count(FamilyInvite.id)).where(
                FamilyInvite.club_id == self.ctx.club_id,
                FamilyInvite.created_by == self.ctx.actor.user_id,
                lately(FamilyInvite.created_at, timedelta(days=1), utcnow()),
            )
        )
        if int(made or 0) >= DAILY_LIMIT:
            raise ValidationFailed({"_": "family.error.limit"})
        for old in self.invites.list(
            self.invites.query().where(
                FamilyInvite.athlete_id == mine.athlete.id,
                FamilyInvite.created_by == self.ctx.actor.user_id,
                FamilyInvite.status == OPEN,
            )
        ):
            old.status = REPLACED
        token = secrets.token_urlsafe(32)  # 256 bits
        row = self.invites.add(
            FamilyInvite(
                athlete_id=mine.athlete.id,
                choice=choice,
                token_hash=hash_token(token),
                expires_at=utcnow() + CODE_LIVES,
                status=OPEN,
                author_name=(self.ctx.actor.display_name or "")[:200],
            )
        )
        self.session.flush()
        bus.publish(
            self.session,
            FamilyInvited(
                club_id=self.ctx.club_id,
                actor_id=self.ctx.actor.user_id,
                invite_id=row.id,
                athlete_id=mine.athlete.id,
            ),
        )
        return row, token

    def shown(self, athlete: Athlete, token: str) -> FamilyInvite | None:
        """The account's own code to draw again, while it works."""
        row = self._open(token)
        if row is None or row.athlete_id != athlete.id:
            return None
        return row if row.created_by == self.ctx.actor.user_id else None

    def was_refused(self, athlete: Athlete, token: str) -> bool:
        """The other person said no to the account's own code."""
        if not _TOKEN.fullmatch(token):
            return False
        found = self.session.scalars(
            self.invites.query().where(
                FamilyInvite.token_hash == hash_token(token),
                FamilyInvite.athlete_id == athlete.id,
                FamilyInvite.created_by == self.ctx.actor.user_id,
                FamilyInvite.status == REFUSED,
            )
        ).first()
        return found is not None

    def _open(self, token: str, *, hold: bool = False) -> FamilyInvite | None:
        if not _TOKEN.fullmatch(token):
            return None
        stmt = self.invites.query().where(FamilyInvite.token_hash == hash_token(token))
        if hold:
            stmt = stmt.with_for_update().execution_options(populate_existing=True)
        row = cast("FamilyInvite | None", self.session.scalars(stmt).first())
        if row is None or row.status != OPEN or aware(row.expires_at) <= utcnow():
            return None
        return row if self._author_holds(row) else None

    def _author_holds(self, row: FamilyInvite) -> bool:
        """Whoever made the code still has the athlete's cabinet."""
        author = Actor(row.created_by, None, self.ctx.club_id, Role.ATHLETE)
        svc = PortalService(self.session, replace(self.ctx, actor=author))
        return any(m.athlete.id == row.athlete_id for m in svc.mine(self.today))

    def offer(self, token: str, *, hold: bool = False) -> Offer:
        """What the code asks this account. ``NotFound``: it has expired, was used or
        never was."""
        row = self._open(token, hold=hold)
        asker = self.session.get(Athlete, row.athlete_id) if row is not None else None
        if row is None or asker is None or asker.deleted_at is not None:
            raise NotFound("FamilyInvite")
        fits, reasons = [], []
        for m in self._mine():
            if m.athlete.id == asker.id:
                reasons.append("family.error.same")
                continue
            wrong = self._answer_problem(row.choice, asker, m)
            if wrong is None or wrong == rules.GUARDIAN_GAP:  # the staff will look at it
                fits.append(m.athlete)
            else:
                reasons.append(wrong)
        problem = None if fits else next(iter(reasons), "family.error.nobody")
        return Offer(row, asker, tuple(fits), problem)

    def _answer_problem(self, choice: str, asker: Athlete, m: Mine) -> str | None:
        parent_answers = choice in (rules.FATHER, rules.MOTHER, rules.GUARDIAN)
        if parent_answers and m.link.relation != "self":
            return "family.error.own_account"
        return _problem(self.session, self.ctx, choice, asker, m.athlete)

    def agree(self, token: str, athlete_id: str) -> FamilyRelation:
        begin_write(self.session)
        offer = self.offer(token, hold=True)
        if offer.problem is not None:
            raise ValidationFailed({"_": offer.problem})
        chosen = next((a for a in offer.fits if a.id == athlete_id), None)
        if chosen is None:
            raise ValidationFailed({"athlete_id": "family.error.who"})
        offer.invite.status = AGREED
        inv = offer.invite
        return self._asked(inv.choice, offer.asker, chosen, inv.author_name, inv.created_by)

    def refuse(self, token: str) -> None:
        begin_write(self.session)
        offer = self.offer(token, hold=True)
        if offer.problem == "family.error.same":  # one's own code: it is for somebody else
            raise ValidationFailed({"_": offer.problem})
        offer.invite.status = REFUSED
        self.session.flush()

    def pair_own(self, athlete_id: str, other_id: str, choice: str) -> FamilyRelation:
        """Two athletes of one account (a parent with two children, or who trains too):
        nobody else has to agree, the staff still confirms."""
        begin_write(self.session)
        mine, other = self.my(athlete_id), self.my(other_id)
        if choice not in self.choices(mine):
            raise ValidationFailed({"choice": "family.error.choice"})
        wrong = self._answer_problem(choice, mine.athlete, other)
        if wrong is not None and wrong != rules.GUARDIAN_GAP:
            raise ValidationFailed({"_": wrong})
        name = (self.ctx.actor.display_name or "")[:200]
        return self._asked(choice, mine.athlete, other.athlete, name, self.ctx.actor.user_id)

    def _alone(self, child: Athlete, user_id: str | None) -> bool:
        """A child under 18 spoke for themselves, by an own account."""
        if user_id is None or rules.is_adult(child, self.today):
            return False
        by = {"athlete_id": child.id, "user_id": user_id, "relation": "self"}
        return bool(_live_links(self.session, self.ctx.club_id, **by))

    def _asked(
        self, choice: str, asker: Athlete, other: Athlete, author: str, author_id: str | None
    ) -> FamilyRelation:
        child = _sides(choice, asker, other)[0]
        spoke = author_id if child.id == asker.id else self.ctx.actor.user_id
        parental = rules.kind_of(choice, asker) in rules.PARENTAL
        row = _add(
            self.session,
            self.ctx,
            choice,
            asker,
            other,
            status=WAITING,
            asked_name=author,
            child_alone=parental and self._alone(child, spoke),
            agreed_name=(self.ctx.actor.display_name or "")[:200],
        )
        bus.publish(
            self.session,
            FamilyAsked(
                club_id=self.ctx.club_id,
                actor_id=self.ctx.actor.user_id,
                relation_id=row.id,
                athlete_id=other.id,
            ),
        )
        return row

    def end(self, athlete_id: str, relation_id: str) -> FamilyRelation:
        """Take the request back, or end a confirmed relation."""
        begin_write(self.session)
        mine = self.my(athlete_id)
        row = _hold(self.session, self.repo, relation_id)
        found = next((r for r in self.family(mine.athlete) if r.relation.id == row.id), None)
        if found is None:
            raise NotFound(f"FamilyRelation {relation_id}")
        if not self.may_end(mine, found):
            raise ValidationFailed({"_": "family.error.ask_staff"})
        _close(self.session, self.ctx, row, WITHDRAWN if row.status == WAITING else ENDED)
        return row


def _hold(session: Session, repo: _Relations, relation_id: str) -> FamilyRelation:
    """The relation as it is now, kept from being changed by somebody else meanwhile."""
    found = session.scalars(repo.query().where(FamilyRelation.id == relation_id)).first()
    if found is not None:
        _hold_parent(session, found.other_id)
    row = session.scalars(
        repo.query()
        .where(FamilyRelation.id == relation_id)
        .with_for_update()
        .execution_options(populate_existing=True)
    ).first()
    if row is None:
        raise NotFound(f"FamilyRelation {relation_id}")
    return cast(FamilyRelation, row)


# ---- the staff -------------------------------------------------------------------------------


def _doubt(r: Relative, today: date) -> bool:
    row = r.relation
    if row.status != CONFIRMED or not r.parental:
        return False
    wrong = rules.problem(row.kind, r.child, r.parent, today)
    return wrong is not None and not (wrong == rules.GUARDIAN_GAP and row.age_checked)


@dataclass(frozen=True)
class StaffRow:
    relative: Relative
    # The other card opens for this person.
    other_visible: bool
    # A confirmation gives the parent the child's cabinet (True), now or once the parent
    # has an own account.
    gives_access: bool
    # Why it cannot be confirmed (a message key); ``rules.GUARDIAN_GAP`` needs the tick.
    problem: str | None
    # Confirmed, but the cards say otherwise now (a corrected birth date or sex).
    doubt: bool
    # The child has another confirmed father (mother): worth a second look.
    second: bool
    # It waits, and this person may confirm or decline it; if not, who does (a message key).
    may_answer: bool
    waits_for: str
    # The confirmation asks whether the documents were seen.
    needs_documents: bool
    may_end: bool
    # Of a confirmed parent of a child under 18: "open", "closed" (by the staff's hand) or
    # "no_account" (the parent has none yet). Empty: there is no access to speak of.
    access: str


class StaffFamily:
    """The staff's side: whoever sees one of the two athletes sees the relation; who answers
    it depends on what it is (the docstring of the module); whoever may change athletes
    writes one down."""

    def __init__(self, session: Session, ctx: ClubContext, perms: PermissionService) -> None:
        self.session = session
        self.ctx = ctx
        self.perms = perms
        self.repo = _Relations(session, ctx)

    def can_edit(self) -> bool:
        return self.perms.decision(EDIT) == Decision.ALLOW

    def _gives_access(self, child: Athlete, kind: str) -> bool:
        return kind in rules.PARENTAL and not rules.is_adult(child, self.ctx.today())

    @cached_property
    def admin_only(self) -> bool:
        """The club's choice, read once: one answer is judged by one rule."""
        return options.by_admin(self.session, self.ctx.club_id)

    def _coaches(self) -> bool:
        """May change athletes, or propose it: the least a word about a family needs."""
        return self.perms.decision(EDIT) in (Decision.ALLOW, Decision.PROPOSE)

    def _by_admin(self, kind: str) -> bool:
        """The club has an administrator confirm this one, by the documents."""
        return kind in rules.PARENTAL and self.admin_only

    def _refused(self, child: Athlete, kind: str) -> str | None:
        """Who answers this relation instead of this person (a message key); None: they may."""
        if kind not in rules.PARENTAL:
            return None if self._coaches() else "family.staff.waits.coach"
        if self._by_admin(kind):
            return None if self.ctx.actor.is_admin else "family.staff.waits.admin"
        if not self.can_edit():
            return "family.staff.waits.head"
        if self._gives_access(child, kind) and not can_manage(self.perms):
            return "family.error.cabinet_right"  # as every other way of opening a cabinet
        return None

    def _check(self, child: Athlete, kind: str) -> None:
        wrong = self._refused(child, kind)
        if wrong == "family.error.cabinet_right":
            raise ValidationFailed({"_": wrong})
        if wrong is not None:
            raise PermissionDenied(EDIT, wrong)

    def _check_documents(self, kind: str, documents: bool) -> bool:
        """Whether the documents were asked for; ``ValidationFailed`` when nobody says that
        they were seen."""
        asked = self._by_admin(kind)
        if asked and not documents:
            raise ValidationFailed({"documents": "family.error.documents"})
        return asked

    def adds_parents(self) -> bool:
        return self.ctx.actor.is_admin or not self.admin_only

    def asks_documents(self) -> bool:
        """The form of a new relation asks about the documents, when it is a parent's."""
        return self.ctx.actor.is_admin and self.admin_only

    def may_end(self, kind: str) -> bool:
        return self.can_edit() if kind in rules.PARENTAL else self._coaches()

    def choices(self, athlete: Athlete) -> tuple[str, ...]:
        """What this person may write down about the athlete."""
        found = rules.choices_for(athlete, self.ctx.today())
        if self.adds_parents():
            return found
        return tuple(c for c in found if rules.kind_of(c, athlete) not in rules.PARENTAL)

    def _access(self, r: Relative) -> str:
        row = r.relation
        if row.status != CONFIRMED or not self._gives_access(r.child, row.kind):
            return ""
        club_id = self.ctx.club_id
        own = _live_links(self.session, club_id, athlete_id=r.parent.id, relation="self")
        if not own:
            return "no_account"
        given = _live_links(self.session, club_id, athlete_id=r.child.id, user_id=own[0].user_id)
        return "open" if given else "closed"

    def _refusal(self, r: Relative) -> str | None:
        if r.relation.status == WAITING and AthleteStatus.LEFT.value in (
            r.athlete.status,
            r.other.status,
        ):
            return "family.error.left"
        if not r.parental:
            return None
        return rules.problem(r.relation.kind, r.child, r.parent, self.ctx.today())

    def _require(self) -> None:
        if not self.can_edit():
            raise PermissionDenied(EDIT)

    def _seen(self, ids: Iterable[str]) -> set[str]:
        wanted = set(ids)
        if not wanted:
            return set()
        stmt = select(Athlete.id).where(
            Athlete.club_id == self.ctx.club_id,
            Athlete.deleted_at.is_(None),
            Athlete.id.in_(wanted),
        )
        return set(self.session.scalars(scoped(stmt, self.ctx)))

    def athlete(self, athlete_id: str) -> Athlete:
        self.perms.require(f"{CORE}.read")
        return PortalService(self.session, self.ctx).athlete(athlete_id)

    def _rows(self, found: list[Relative]) -> list[StaffRow]:
        seen = self._seen(r.other.id for r in found)
        parents = _relatives(
            self.session, self.ctx.club_id, {r.child.id for r in found if r.parental}, (CONFIRMED,)
        )
        today, out = self.ctx.today(), []
        for r in found:
            row = r.relation
            waits = self._refused(r.child, row.kind) if row.status == WAITING else None
            out.append(
                StaffRow(
                    r,
                    r.other.id in seen,
                    self._gives_access(r.child, row.kind),
                    self._refusal(r),
                    _doubt(r, today),
                    row.kind in (rules.FATHER, rules.MOTHER)
                    and any(
                        p.relation.kind == row.kind
                        and p.relation.id != row.id
                        and p.relation.athlete_id == row.athlete_id
                        for p in parents
                    ),
                    row.status == WAITING and waits is None,
                    waits or "",
                    row.status == WAITING and self._by_admin(row.kind),
                    row.status == CONFIRMED and self.may_end(row.kind),
                    self._access(r),
                )
            )
        return out

    def of(self, athlete: Athlete) -> list[StaffRow]:
        """The athlete's family, those that wait first."""
        found = _relatives(self.session, self.ctx.club_id, [athlete.id], LIVE)
        found.sort(key=lambda r: r.relation.status != WAITING)
        return self._rows(found)

    def waiting(self, relation_id: str | None = None) -> list[Relative]:
        """What this person may answer, each once, on the card they can open."""
        if not self._coaches():
            return []
        stmt = select(FamilyRelation).where(
            FamilyRelation.club_id == self.ctx.club_id,
            FamilyRelation.deleted_at.is_(None),
            FamilyRelation.status == WAITING,
        )
        if relation_id is not None:
            stmt = stmt.where(FamilyRelation.id == relation_id)
        rows = self.session.scalars(stmt).all()
        seen = self._seen(i for r in rows for i in (r.athlete_id, r.other_id))
        found = _relatives(self.session, self.ctx.club_id, seen, (WAITING,))
        wanted, out = {r.id for r in rows}, []
        for r in found:
            if self._refused(r.child, r.relation.kind) is not None:
                continue
            if r.relation.id in wanted:
                wanted.discard(r.relation.id)
                out.append(r)
        return out

    def doubtful(self) -> list[Relative]:
        """Confirmed parents whom the cards no longer allow, each once."""
        if not self.can_edit():
            return []
        rows = _parental(self.session, self.ctx.club_id)
        seen = self._seen(i for r in rows for i in (r.athlete_id, r.other_id))
        today, out = self.ctx.today(), {}
        for r in _relatives(self.session, self.ctx.club_id, seen, (CONFIRMED,)):
            if _doubt(r, today):
                out.setdefault(r.relation.id, r)
        return list(out.values())

    def _open(self, athlete_id: str, relation_id: str) -> tuple[Athlete, FamilyRelation]:
        if not self._coaches():
            raise PermissionDenied(EDIT)
        begin_write(self.session)
        athlete = self.athlete(athlete_id)
        row = _hold(self.session, self.repo, relation_id)
        if athlete.id not in (row.athlete_id, row.other_id):
            raise NotFound(f"FamilyRelation {relation_id}")
        return athlete, row

    def _waiting_one(self, athlete_id: str, relation_id: str) -> FamilyRelation:
        _athlete, row = self._open(athlete_id, relation_id)
        if row.status != WAITING:
            raise ValidationFailed({"_": "family.error.done"})
        child = self.session.get(Athlete, row.athlete_id)
        if child is None:
            raise NotFound(f"FamilyRelation {relation_id}")
        self._check(child, row.kind)
        return row

    def _decided(self, row: FamilyRelation) -> None:
        row.decided_name = (self.ctx.actor.display_name or "")[:200]
        row.decided_at = utcnow()

    def confirm(
        self, athlete_id: str, relation_id: str, checked: bool = False, documents: bool = False
    ) -> FamilyRelation:
        """It is true. The rules are asked again: a card may have been corrected since."""
        row = self._waiting_one(athlete_id, relation_id)
        child, parent = (self.session.get(Athlete, i) for i in (row.athlete_id, row.other_id))
        if child is None or parent is None or child.deleted_at or parent.deleted_at:
            raise ValidationFailed({"_": "family.error.gone"})
        if AthleteStatus.LEFT.value in (child.status, parent.status):
            raise ValidationFailed({"_": "family.error.left"})
        wrong = rules.problem(row.kind, child, parent, self.ctx.today())
        if wrong is not None and not (wrong == rules.GUARDIAN_GAP and checked):
            raise ValidationFailed({"_": wrong})
        row.documents_seen = self._check_documents(row.kind, documents)
        row.age_checked = wrong is not None
        row.status = CONFIRMED
        row.access_allowed = can_manage(self.perms)
        self._decided(row)
        self.session.flush()
        sync_access(self.session, self.ctx, row)
        self.session.flush()
        _tell(self.session, self.ctx, row)
        return row

    def decline(self, athlete_id: str, relation_id: str) -> FamilyRelation:
        row = self._waiting_one(athlete_id, relation_id)
        self._decided(row)
        _close(self.session, self.ctx, row, DECLINED)
        return row

    def end(self, athlete_id: str, relation_id: str) -> FamilyRelation:
        _athlete, row = self._open(athlete_id, relation_id)
        if row.status != CONFIRMED:
            raise ValidationFailed({"_": "family.error.done"})
        if not self.may_end(row.kind):
            raise PermissionDenied(EDIT)
        _close(self.session, self.ctx, row, ENDED)
        return row

    def candidates(self, athlete: Athlete) -> list[Athlete]:
        """Whom the person may write down as family: the athletes they see, but those who
        left and those who are in a relation with this one already."""
        if not self.can_edit():
            return []
        known = {r.other.id for r in _relatives(self.session, self.ctx.club_id, [athlete.id], LIVE)}
        stmt = select(Athlete).where(
            Athlete.club_id == self.ctx.club_id,
            Athlete.deleted_at.is_(None),
            Athlete.status != AthleteStatus.LEFT.value,
            Athlete.id.not_in({athlete.id, *known}),
        )
        return list(self.session.scalars(scoped(stmt, self.ctx).order_by(Athlete.sort_name)))

    def create(
        self,
        athlete_id: str,
        other_id: str,
        choice: str,
        checked: bool = False,
        documents: bool = False,
    ) -> FamilyRelation:
        """The staff knows the family: confirmed at once. Both cards must be theirs to
        see, for nobody of the family has agreed to anything here."""
        self._require()
        begin_write(self.session)
        athlete = self.athlete(athlete_id)
        if choice not in rules.CHOICES:
            raise ValidationFailed({"choice": "family.error.choice"})
        if other_id not in self._seen([other_id]):
            raise ValidationFailed({"other_id": "family.error.who"})
        other = self.athlete(other_id)
        wrong = _problem(self.session, self.ctx, choice, athlete, other)
        if wrong is not None and not (wrong == rules.GUARDIAN_GAP and checked):
            raise ValidationFailed({"_": wrong})
        kind = rules.kind_of(choice, athlete)
        self._check(_sides(choice, athlete, other)[0], kind)
        seen = self._check_documents(kind, documents)
        row = _add(
            self.session,
            self.ctx,
            choice,
            athlete,
            other,
            status=CONFIRMED,
            age_checked=wrong is not None,
            documents_seen=seen,
            access_allowed=can_manage(self.perms),
        )
        self._decided(row)
        sync_access(self.session, self.ctx, row)
        self.session.flush()
        _tell(self.session, self.ctx, row)
        return row


def deciders(session: Session, row: FamilyRelation) -> dict[str, str]:
    """The active staff who find the relation waiting for them now, each asked with their
    own rights and member clubs: account id -> id of the athlete whose card they open."""
    people = session.execute(
        select(User.id, User.display_name, UserClub)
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
    found = {}
    for user_id, name, membership in people:
        # The tier of their session: a coach may have the powers of an administrator.
        actor = Actor(user_id, name, row.club_id, membership.tier)
        if not access.is_enabled(MODULE, actor.role):
            continue
        if blocked_request(session, actor, MODULE, "/athletes"):
            continue  # the administrator hid the athletes from this coach
        ctx = ClubContext(row.club_id, actor, zone=zone)
        for r in StaffFamily(session, ctx, PermissionService(session, actor)).waiting(row.id):
            found[user_id] = r.athlete.id
    return found
