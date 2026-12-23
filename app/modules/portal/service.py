"""The personal cabinet: who is linked to which athlete, what the cabinet shows, and how
the staff gives and takes away the access.

The age rule: until 15 only a parent can have the account; from 15 the athlete can have
their own; a parent's access ends when the athlete turns 18.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import date
from typing import Any

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.core.changes.handlers import handlers
from app.core.changes.service import ChangeRequestService
from app.core.clock import club_today
from app.core.config import Settings
from app.core.context import Actor, ClubContext
from app.core.db import savepoint, utcnow
from app.core.errors import ValidationFailed
from app.core.i18n import Translator, get_translator
from app.core.invitations.service import InvitationService, InviteOption, state_of
from app.core.models import ChangeRequest, ClubRole, Invitation, Role, User, UserClub
from app.core.modules.registry import ModuleAccess
from app.core.rbac.service import PermissionService
from app.core.tenancy import NotFound, TenantRepository
from app.modules.athletes import selfedit
from app.modules.athletes.domain import age_on
from app.modules.athletes.models import Athlete
from app.modules.athletes.queries import scoped
from app.modules.portal.models import PortalLink

ACCOUNT = "athlete.account"
OPTION_KEY = "athlete"
RELATIONS = ("self", "parent")
SELF_AGE = 15  # from this age the athlete can have an account of their own
ADULT_AGE = 18  # a parent's access ends
PORTAL = "portal"  # this module's name in the registry


def cabinets_on(session: Session, club_id: str) -> bool:
    """The personal cabinets are open: the club keeps this module switched on for the role
    ``athlete``. Modules that put a page into the cabinets and depend on ``portal`` ask
    here instead of carrying their own copy."""
    return ModuleAccess(session, club_id).is_enabled(PORTAL, Role.ATHLETE)


def role_label(session: Session, actor: Actor) -> str | None:
    """``core.actor_role_label``: an athlete-role account is named by its live links: the
    athlete's own account, a parent's, or both at once (an athlete who is also a parent
    of another one). No live link: the plain role name."""
    if actor.role != Role.ATHLETE or not actor.user_id or not actor.club_id:
        return None
    kinds = set(
        session.scalars(
            select(PortalLink.relation).where(
                PortalLink.club_id == actor.club_id,
                PortalLink.user_id == actor.user_id,
                PortalLink.deleted_at.is_(None),
                PortalLink.ended_at.is_(None),
            )
        )
    )
    if kinds == {"self", "parent"}:
        return "portal.role.self_parent"
    if kinds == {"parent"}:
        return "portal.role.parent"
    return "portal.role.self" if kinds == {"self"} else None


def sync_cabinet_role(session: Session, club_id: str, user_id: str) -> None:
    """The cabinet role follows the account's live links (owner's decision Q2): only
    children linked as a parent — ``parent``; an own link, or no link — ``athlete``.
    Called whenever a link is made or ended; the caller commits."""
    membership = session.get(UserClub, (user_id, club_id))
    if membership is None or membership.role != Role.ATHLETE.value:
        return
    kinds = set(
        session.scalars(
            select(PortalLink.relation).where(
                PortalLink.club_id == club_id,
                PortalLink.user_id == user_id,
                PortalLink.deleted_at.is_(None),
                PortalLink.ended_at.is_(None),
            )
        )
    )
    wanted = ClubRole.PARENT if kinds == {"parent"} else ClubRole.ATHLETE
    if membership.club_role != wanted.value:
        membership.set_club_role(wanted)
        session.flush()


class _LinkRepo(TenantRepository[PortalLink]):
    model = PortalLink


def allowed_relations(athlete: Athlete, today: date) -> tuple[str, ...]:
    """Who can be given the cabinet of this athlete today."""
    age = age_on(athlete.birth_date, today)
    if age < SELF_AGE:
        return ("parent",)
    return ("self", "parent") if age < ADULT_AGE else ("self",)


def link_valid(link: PortalLink, athlete: Athlete, today: date) -> bool:
    """A link works while it is not ended; a parent's one only while the child is a minor."""
    if link.ended_at is not None or link.deleted_at is not None:
        return False
    return link.relation != "parent" or age_on(athlete.birth_date, today) < ADULT_AGE


@dataclass(frozen=True)
class Mine:
    """An athlete the signed-in user may look at in the cabinet."""

    link: PortalLink
    athlete: Athlete


def sees_coach_contacts(mine: Mine, today: date) -> bool:
    """Whether this account is shown the coaches' numbers. The coaches agree to parents and
    adult athletes (the notice on their profile says so): an athlete under 18 with an account
    of their own is neither, and sees the names alone."""
    return mine.link.relation == "parent" or age_on(mine.athlete.birth_date, today) >= ADULT_AGE


@dataclass(frozen=True)
class OwnRequest:
    """A change the account asked for, in words: (field label, new value) pairs."""

    cr: ChangeRequest
    rows: list[tuple[str, str]]


@dataclass(frozen=True)
class LinkRow:
    link: PortalLink
    user: User
    valid: bool


class PortalService:
    def __init__(self, session: Session, ctx: ClubContext) -> None:
        self.session = session
        self.ctx = ctx
        self.links = _LinkRepo(session, ctx)

    # ---- the athlete's (or the parent's) side ---------------------------------------------

    def mine(self, today: date) -> list[Mine]:
        """Athletes linked to the signed-in user, by name."""
        if not self.ctx.actor.user_id:
            return []
        rows = self.session.execute(
            select(PortalLink, Athlete)
            .join(Athlete, Athlete.id == PortalLink.athlete_id)
            .where(
                PortalLink.club_id == self.ctx.club_id,
                PortalLink.user_id == self.ctx.actor.user_id,
                PortalLink.deleted_at.is_(None),
                PortalLink.ended_at.is_(None),
                Athlete.club_id == self.ctx.club_id,
                Athlete.deleted_at.is_(None),
            )
            .order_by(Athlete.sort_name)
        ).all()
        return [Mine(link, a) for link, a in rows if link_valid(link, a, today)]

    def my_athlete(self, athlete_id: str, today: date) -> Mine:
        found = next((m for m in self.mine(today) if m.athlete.id == athlete_id), None)
        if found is None:
            raise NotFound(f"Athlete {athlete_id}")
        return found

    # ---- own data: every edit waits for a coach or an administrator -----------------------

    def edit_values(self, athlete: Athlete) -> dict[str, Any]:
        return selfedit.own_values(self.session, self.ctx, athlete)

    def propose(self, athlete: Athlete, raw: Mapping[str, Any], today: date) -> selfedit.Outcome:
        """Ask for the changes; the caller has checked that the athlete is the actor's
        own (``my_athlete``). Does not commit."""
        return selfedit.propose_own(self.session, self.ctx, athlete, raw, today)

    def _worded(self, cr: ChangeRequest, t: Translator) -> OwnRequest:
        handler = handlers.get(cr.entity_type)
        assert handler is not None
        return OwnRequest(
            cr,
            [
                (
                    t.gettext(handler.field_label_key(f)),
                    handler.format_value(self.session, self.ctx, f, v, t),
                )
                for f, v in cr.payload.items()
            ],
        )

    def requests(
        self, athlete: Athlete, t: Translator
    ) -> tuple[list[OwnRequest], list[OwnRequest]]:
        """(waiting, lately decided) requests of the actor about the athlete."""
        pending, done = selfedit.own_requests(self.session, self.ctx, athlete)
        return [self._worded(c, t) for c in pending], [self._worded(c, t) for c in done]

    def withdraw(self, change_id: str, today: date) -> ChangeRequest:
        """Take back the actor's own waiting request about one of their athletes."""
        svc = ChangeRequestService(self.session, self.ctx)
        cr = svc.get(change_id)
        if cr.entity_type != selfedit.ENTITY or not cr.entity_id:
            raise NotFound(f"ChangeRequest {change_id}")
        self.my_athlete(cr.entity_id, today)
        return svc.withdraw(cr.id)

    # ---- the staff's side ---------------------------------------------------------------------

    def athlete(self, athlete_id: str) -> Athlete:
        """An athlete the staff member may see (the coach's member clubs apply)."""
        stmt = select(Athlete).where(
            Athlete.club_id == self.ctx.club_id,
            Athlete.deleted_at.is_(None),
            Athlete.id == athlete_id,
        )
        found = self.session.scalars(scoped(stmt, self.ctx)).first()
        if found is None:
            raise NotFound(f"Athlete {athlete_id}")
        return found

    def links_of(self, athlete: Athlete, today: date) -> list[LinkRow]:
        """Accounts that have (or had until 18) access to the athlete's cabinet. A
        removed account is listed too: restoring it would bring the access back, so the
        staff must be able to close it."""
        rows = self.session.execute(
            select(PortalLink, User)
            .join(User, User.id == PortalLink.user_id)
            .where(
                PortalLink.club_id == self.ctx.club_id,
                PortalLink.athlete_id == athlete.id,
                PortalLink.deleted_at.is_(None),
                PortalLink.ended_at.is_(None),
            )
            .order_by(PortalLink.created_at)
        ).all()
        return [
            LinkRow(link, user, link_valid(link, athlete, today) and user.deleted_at is None)
            for link, user in rows
        ]

    def candidates(self, athlete: Athlete) -> list[User]:
        """Accounts of athletes and parents of this club that have no access to this
        athlete yet: a parent of two children needs one account, not two. A coach is
        offered only the accounts that already see an athlete of the coach's own."""
        live = (
            PortalLink.club_id == self.ctx.club_id,
            PortalLink.deleted_at.is_(None),
            PortalLink.ended_at.is_(None),
        )
        linked = select(PortalLink.user_id).where(*live, PortalLink.athlete_id == athlete.id)
        stmt = (
            select(User)
            .join(UserClub, UserClub.user_id == User.id)
            .where(
                UserClub.club_id == self.ctx.club_id,
                UserClub.role == Role.ATHLETE.value,
                User.deleted_at.is_(None),
                User.is_active.is_(True),
                User.id.not_in(linked),
            )
            .order_by(User.display_name, User.username)
        )
        if not self.ctx.actor.is_admin:
            known = scoped(
                select(PortalLink.user_id)
                .join(Athlete, Athlete.id == PortalLink.athlete_id)
                .where(*live, Athlete.club_id == self.ctx.club_id, Athlete.deleted_at.is_(None)),
                self.ctx,
            )
            stmt = stmt.where(User.id.in_(known))
        return list(self.session.scalars(stmt))

    def link_account(
        self, athlete: Athlete, user_id: str, relation: str, today: date
    ) -> PortalLink:
        """Give an account that exists already the cabinet of one more athlete. The
        caller has checked the actor's right, as for ``invite``."""
        errors: dict[str, str] = {}
        if relation not in RELATIONS:
            errors["relation"] = "portal.error.relation"
        elif relation not in allowed_relations(athlete, today):
            errors["relation"] = f"portal.error.relation.{relation}"
        user = next((u for u in self.candidates(athlete) if u.id == user_id), None)
        if user is None:
            errors["user_id"] = "portal.error.account"
        if errors or user is None:
            raise ValidationFailed(errors)
        link = PortalLink(
            club_id=self.ctx.club_id, user_id=user.id, athlete_id=athlete.id, relation=relation
        )
        try:
            with savepoint(self.session):
                self.links.add(link)
                self.session.flush()
        except IntegrityError as exc:  # the same form sent twice
            raise ValidationFailed({"user_id": "portal.error.account"}) from exc
        sync_cabinet_role(self.session, self.ctx.club_id, user.id)
        return link

    def end_link(self, athlete: Athlete, link_id: str) -> None:
        """Take the access away. The account stays; without another athlete linked to it
        the cabinet is empty."""
        link = self.links.get(link_id)
        if link.athlete_id != athlete.id or link.ended_at is not None:
            raise NotFound(f"PortalLink {link_id}")
        self.links.update(link, {"ended_at": utcnow()})
        sync_cabinet_role(self.session, self.ctx.club_id, link.user_id)
        # What the account asked to change and nobody decided yet goes with the access.
        note = get_translator("uk").gettext("portal.requests.access_ended")
        selfedit.void_requests(self.session, self.ctx, athlete, link.user_id, note)

    def waiting(self, athlete: Athlete, settings: Settings) -> list[Invitation]:
        """Invitations to this athlete's cabinet that nobody has used yet."""
        every = InvitationService(self.session, settings).waiting_for(
            self.ctx.club_id, Role.ATHLETE.value
        )
        return [i for i in every if _option(i).get("athlete_id") == athlete.id]

    def invitation_state(self, inv: Invitation, settings: Settings) -> str:
        """pending, expired, or void: the link opens nothing any more (the athlete grew
        out of this kind of access, or the person who invited may not invite now)."""
        state = state_of(inv)
        svc = InvitationService(self.session, settings)
        if state == "pending" and (svc.inviter(inv) is None or not svc.honoured(inv)):
            return "void"
        return state

    def invitation(self, athlete: Athlete, invitation_id: str, settings: Settings) -> Invitation:
        found = next((i for i in self.waiting(athlete, settings) if i.id == invitation_id), None)
        if found is None:
            raise NotFound(f"Invitation {invitation_id}")
        return found

    def invite(
        self, athlete: Athlete, relation: str, display_name: str, settings: Settings, today: date
    ) -> tuple[Invitation, str]:
        """An invitation to the athlete's cabinet and its token. The caller has checked
        that the actor may give this access (``athlete.account`` and the athlete)."""
        if relation not in RELATIONS:
            raise ValidationFailed({"relation": "portal.error.relation"})
        if relation not in allowed_relations(athlete, today):
            raise ValidationFailed({"relation": f"portal.error.relation.{relation}"})
        return InvitationService(self.session, settings).create(
            self.ctx.actor,
            role=Role.ATHLETE.value,
            display_name=display_name,
            option_values={OPTION_KEY: [athlete.id, relation]},
            authorized=True,
        )


def _option(inv: Invitation) -> dict[str, Any]:
    value = (inv.options or {}).get(OPTION_KEY)
    return value if isinstance(value, dict) else {}


def can_manage(perms: PermissionService) -> bool:
    return perms.can(f"{ACCOUNT}.update")


# ---- invitation.option: the athlete an invitation is for -------------------------------------


def _clean(session: Session, club_id: str, values: Sequence[str]) -> dict[str, str]:
    athlete_id, relation = [*values, "", ""][:2]
    athlete = session.scalar(
        select(Athlete).where(
            Athlete.club_id == club_id, Athlete.deleted_at.is_(None), Athlete.id == athlete_id
        )
    )
    if athlete is None:
        raise ValidationFailed({"athlete_id": "portal.error.athlete"})
    if relation not in RELATIONS:
        raise ValidationFailed({"relation": "portal.error.relation"})
    if relation not in allowed_relations(athlete, club_today(session, club_id)):
        raise ValidationFailed({"relation": f"portal.error.relation.{relation}"})
    return {"athlete_id": athlete.id, "relation": relation}


def _apply(session: Session, club_id: str, user: User, value: Any) -> None:
    """The account exists now: link it to the athlete, when the invitation still fits
    (the athlete may have been removed, or have grown out of a parent's access)."""
    data = value if isinstance(value, dict) else {}
    athlete = session.scalar(
        select(Athlete).where(
            Athlete.club_id == club_id,
            Athlete.deleted_at.is_(None),
            Athlete.id == str(data.get("athlete_id") or ""),
        )
    )
    relation = str(data.get("relation") or "")
    if athlete is None:
        return
    if relation not in allowed_relations(athlete, club_today(session, club_id)):
        return
    session.add(
        PortalLink(club_id=club_id, user_id=user.id, athlete_id=athlete.id, relation=relation)
    )
    session.flush()
    sync_cabinet_role(session, club_id, user.id)


def _usable(session: Session, inv: Invitation) -> bool:
    """A cabinet invitation is good while the athlete is there and of an age for this
    relation, and while the person who issued it could still issue it today."""
    data = _option(inv)
    athlete = session.scalar(
        select(Athlete).where(
            Athlete.club_id == inv.club_id,
            Athlete.deleted_at.is_(None),
            Athlete.id == str(data.get("athlete_id") or ""),
        )
    )
    if athlete is None:
        return False
    today = club_today(session, inv.club_id)
    if data.get("relation") not in allowed_relations(athlete, today):
        return False
    issuer = session.execute(
        select(User, UserClub.role)
        .join(UserClub, UserClub.user_id == User.id)
        .where(
            User.id == (inv.created_by or ""),
            User.deleted_at.is_(None),
            User.is_active.is_(True),
            UserClub.club_id == inv.club_id,
        )
    ).first()
    if issuer is None:
        return False
    user, role = issuer
    if role == Role.ADMIN.value:
        return True
    if role != Role.COACH.value:
        return False
    actor = Actor(user.id, user.display_name, inv.club_id, Role.COACH)
    if not can_manage(PermissionService(session, actor)):
        return False
    mine = scoped(
        select(Athlete.id).where(Athlete.id == athlete.id),
        ClubContext(club_id=inv.club_id, actor=actor),
    )
    return session.scalar(mine) is not None


def _describe(session: Session, club_id: str, value: Any) -> str:
    data = value if isinstance(value, dict) else {}
    athlete = session.scalar(
        select(Athlete).where(
            Athlete.club_id == club_id,
            Athlete.deleted_at.is_(None),
            Athlete.id == str(data.get("athlete_id") or ""),
        )
    )
    if athlete is None:
        return ""
    t = get_translator("uk")
    key = "portal.invite.describe." + ("parent" if data.get("relation") == "parent" else "self")
    return t.gettext(key, name=athlete.full_name)


INVITE_OPTION = InviteOption(
    key=OPTION_KEY,
    template="portal/_invite_option.html",  # not used: the admin dialog invites staff only
    roles=(Role.ATHLETE.value,),
    choices=lambda _session, _club_id: None,
    clean=_clean,
    apply=_apply,
    describe=_describe,
    usable=_usable,
)


def first_step(session: Session, club_id: str, user: User) -> str:
    """``invitation.first_step``: a new cabinet begins with the contacts of the family."""
    athlete_id = session.scalar(
        select(PortalLink.athlete_id).where(
            PortalLink.club_id == club_id,
            PortalLink.user_id == user.id,
            PortalLink.ended_at.is_(None),
            PortalLink.deleted_at.is_(None),
        )
    )
    return f"/my/edit?a={athlete_id}&first=1" if athlete_id else ""


def invitation_relation(inv: Invitation) -> str:
    return str(_option(inv).get("relation") or "self")
