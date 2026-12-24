"""The coach's number for families: who agreed to be shown, what is shown and who has not
decided yet.

A coach is shown to a family only after reading, on the own profile, what exactly families
will see, and ticking it (``UserProfile.shown_to_families_at``). Until then families see
the name alone, as before; an update shows nobody's number by itself. The agreement goes
with the number: a profile without a phone has none.
"""

from __future__ import annotations

from collections.abc import Collection, Iterator
from dataclasses import dataclass
from enum import StrEnum

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.core.attention import AttentionItem, AttentionQuery, AttentionSource
from app.core.contact_ways import ContactWay
from app.core.context import ClubContext
from app.core.models import LEADING_CLUB_ROLES, STAFF_ROLES, ClubRole, User, UserClub
from app.core.rbac.admin_rights import visible_users
from app.modules.athletes.coach_contacts import teaching
from app.modules.athletes.extensions import CoachContact
from app.modules.profiles.models import UserProfile

ME = "/me#families"


class FamilyState(StrEnum):
    SHOWN = "shown"
    UNCONFIRMED = "unconfirmed"  # has a number, has not agreed
    NO_PHONE = "no_phone"


def state_of(profile: UserProfile | None) -> FamilyState:
    if profile is None or not profile.phone:
        return FamilyState.NO_PHONE
    if profile.shown_to_families_at is None:
        return FamilyState.UNCONFIRMED
    return FamilyState.SHOWN


def contacts(session: Session, club_id: str, user_ids: Collection[str]) -> dict[str, CoachContact]:
    """``athlete.coach_contacts``: of these people, the working staff who may lead trainings
    of this club and agreed. The birth date, the bio, the photo and an address the coach did
    not choose as a way never leave the profile through here."""
    rows = session.execute(
        select(User, UserProfile)
        .join(UserProfile, UserProfile.user_id == User.id)
        .join(UserClub, UserClub.user_id == User.id)
        .where(
            User.id.in_(user_ids),
            User.is_active.is_(True),
            User.deleted_at.is_(None),
            UserClub.club_id == club_id,
            UserClub.club_role.in_(LEADING_CLUB_ROLES),
            UserProfile.deleted_at.is_(None),
            UserProfile.shown_to_families_at.is_not(None),
        )
    )
    found = {}
    for user, profile in rows:
        if not profile.phone:
            continue
        ways = tuple(profile.contact_ways or ())
        found[user.id] = CoachContact(
            name=user.display_name,
            phone=profile.phone,
            ways=ways,
            email=(profile.public_email or "") if ContactWay.EMAIL in ways else "",
            telegram=(profile.telegram_username or "") if ContactWay.TELEGRAM in ways else "",
        )
    return found


@dataclass(frozen=True)
class CoachState:
    user: User
    state: FamilyState


def states(session: Session, ctx: ClubContext) -> list[CoachState]:
    """For the administrator: the coaches of the club's groups and private trainings, and
    whether families see their number. The number itself is not here."""
    ids = teaching(session, ctx.club_id, ctx.today())
    if not ids:
        return []
    rows = session.execute(
        select(User, UserProfile)
        .join(UserClub, UserClub.user_id == User.id)
        .outerjoin(UserProfile, (UserProfile.user_id == User.id) & UserProfile.deleted_at.is_(None))
        .where(
            User.id.in_(ids),
            User.is_active.is_(True),
            User.deleted_at.is_(None),
            UserClub.club_id == ctx.club_id,
            UserClub.club_role.in_(LEADING_CLUB_ROLES),
            visible_users(ctx.actor),
        )
        .order_by(User.display_name)
    )
    return [CoachState(user, state_of(profile)) for user, profile in rows]


def _club_role(session: Session, ctx: ClubContext) -> str | None:
    return session.scalar(
        select(UserClub.club_role).where(
            UserClub.club_id == ctx.club_id, UserClub.user_id == ctx.actor.user_id
        )
    )


def leads(session: Session, ctx: ClubContext) -> bool:
    """The actor has a group or a private training ahead: families look for the number."""
    return _club_role(session, ctx) in LEADING_CLUB_ROLES and ctx.actor.user_id in teaching(
        session, ctx.club_id, ctx.today()
    )


def asked(session: Session, ctx: ClubContext, profile: UserProfile) -> bool:
    """Whether the own profile puts the question: to coaches, to whoever leads trainings and
    to who has agreed (to be able to take it back)."""
    return (
        profile.shown_to_families_at is not None
        or _club_role(session, ctx) in (ClubRole.COACH, ClubRole.HEAD_COACH)
        or leads(session, ctx)
    )


def in_several_clubs(session: Session, ctx: ClubContext) -> bool:
    """The person works in more than one club of this installation. The agreement is kept
    with the profile, one for the person, so it holds in each of them: the profile says so."""
    count = session.scalar(
        select(func.count(UserClub.club_id.distinct())).where(
            UserClub.user_id == ctx.actor.user_id, UserClub.role.in_(STAFF_ROLES)
        )
    )
    return int(count or 0) > 1


def first_step(session: Session, club_id: str, user: User) -> str:
    """``invitation.first_step``: new staff begin with their contacts."""
    staff = any(m.club_id == club_id and m.role in STAFF_ROLES for m in user.memberships)
    return "/me?first=1#contacts-h" if staff else ""


def _undecided(q: AttentionQuery) -> Iterator[AttentionItem]:
    """The coach's own reminder."""
    if not leads(q.session, q.ctx):
        return
    profile = q.session.scalar(
        select(UserProfile).where(
            UserProfile.user_id == q.ctx.actor.user_id, UserProfile.deleted_at.is_(None)
        )
    )
    state = state_of(profile)
    if state != FamilyState.SHOWN:
        yield AttentionItem(
            key="me",
            occurrence=state.value,
            title=q.t.gettext(f"profiles.attention.{state}"),
            detail=q.t.gettext(f"profiles.attention.{state}.detail"),
            href=ME,
            action_key="profiles.attention.open",
        )


ATTENTION = [
    AttentionSource(
        "profiles.families",
        "profiles.attention.title",
        _undecided,
        icon="phone",
        order=85,
        # Who may not read groups leads none: no empty section in the menu for them.
        permissions=("training.group",),
    )
]
