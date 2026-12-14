"""The personal cabinet: who is linked to which athlete, what the cabinet shows, and how
the staff gives and takes away the access.

The age rule: until 15 only a parent can have the account; from 15 the athlete can have
their own; a parent's access ends when the athlete turns 18.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import date
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.config import Settings
from app.core.context import ClubContext
from app.core.db import utcnow
from app.core.errors import ValidationFailed
from app.core.i18n import get_translator
from app.core.invitations.service import InvitationService, InviteOption, state_of
from app.core.models import Invitation, Role, User, UserClub
from app.core.modules.registry import ModuleAccess, registry
from app.core.rbac.service import PermissionService
from app.core.tenancy import NotFound, TenantRepository
from app.modules.athletes.domain import age_on
from app.modules.athletes.extensions import PORTAL_CARD, PortalCard
from app.modules.athletes.models import Athlete
from app.modules.athletes.queries import scoped
from app.modules.portal.models import PortalLink

ACCOUNT = "athlete.account"
OPTION_KEY = "athlete"
RELATIONS = ("self", "parent")
SELF_AGE = 15  # from this age the athlete can have an account of their own
ADULT_AGE = 18  # a parent's access ends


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


@dataclass(frozen=True)
class Card:
    card: PortalCard
    data: dict[str, Any]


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

    def cards(self, athlete: Athlete, today: date) -> list[Card]:
        """What the enabled modules have to say to this athlete, in their order."""
        access = ModuleAccess(self.session, self.ctx.club_id)
        found: list[Card] = []
        for module, item in registry.extensions(PORTAL_CARD):
            if not isinstance(item, PortalCard) or not access.is_enabled(module, Role.ATHLETE):
                continue
            data = item.context(self.session, self.ctx.club_id, athlete, today)
            if data is not None:
                found.append(Card(item, data))
        return sorted(found, key=lambda c: c.card.order)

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
        """Accounts that have (or had until 18) access to the athlete's cabinet."""
        rows = self.session.execute(
            select(PortalLink, User)
            .join(User, User.id == PortalLink.user_id)
            .where(
                PortalLink.club_id == self.ctx.club_id,
                PortalLink.athlete_id == athlete.id,
                PortalLink.deleted_at.is_(None),
                PortalLink.ended_at.is_(None),
                User.deleted_at.is_(None),
            )
            .order_by(PortalLink.created_at)
        ).all()
        return [LinkRow(link, user, link_valid(link, athlete, today)) for link, user in rows]

    def candidates(self, athlete: Athlete) -> list[User]:
        """Accounts of athletes and parents of this club that have no access to this
        athlete yet: a parent of two children needs one account, not two."""
        linked = select(PortalLink.user_id).where(
            PortalLink.club_id == self.ctx.club_id,
            PortalLink.athlete_id == athlete.id,
            PortalLink.deleted_at.is_(None),
            PortalLink.ended_at.is_(None),
        )
        return list(
            self.session.scalars(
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
        )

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
        return self.links.add(
            PortalLink(
                club_id=self.ctx.club_id, user_id=user.id, athlete_id=athlete.id, relation=relation
            )
        )

    def end_link(self, athlete: Athlete, link_id: str) -> None:
        """Take the access away. The account stays; without another athlete linked to it
        the cabinet is empty."""
        link = self.links.get(link_id)
        if link.athlete_id != athlete.id or link.ended_at is not None:
            raise NotFound(f"PortalLink {link_id}")
        self.links.update(link, {"ended_at": utcnow()})

    def waiting(self, athlete: Athlete, settings: Settings) -> list[Invitation]:
        """Invitations to this athlete's cabinet that nobody has used yet."""
        every = InvitationService(self.session, settings).waiting_for(
            self.ctx.club_id, Role.ATHLETE.value
        )
        return [i for i in every if _option(i).get("athlete_id") == athlete.id]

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
    if relation not in allowed_relations(athlete, date.today()):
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
    if athlete is None or relation not in allowed_relations(athlete, date.today()):
        return
    session.add(
        PortalLink(club_id=club_id, user_id=user.id, athlete_id=athlete.id, relation=relation)
    )
    session.flush()


def _describe(session: Session, club_id: str, value: Any) -> str:
    data = value if isinstance(value, dict) else {}
    athlete = session.scalar(
        select(Athlete).where(
            Athlete.club_id == club_id, Athlete.id == str(data.get("athlete_id") or "")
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
)


def invitation_relation(inv: Invitation) -> str:
    return str(_option(inv).get("relation") or "self")


def invitation_state(inv: Invitation) -> str:
    return state_of(inv)
