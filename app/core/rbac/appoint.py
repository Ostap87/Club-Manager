"""A coach appoints his own helpers (owner's decision Q2-6): a coach may appoint assistants
or coaches of his own with somewhat narrower powers; wider powers come only from the
super-administrator.

The rules, in one place for the invitations (core) and the page of the coach (module
``myteam``):

* who appoints whom (``SCOPE``): a head coach appoints coaches and assistants, a coach
  appoints assistants, an assistant nobody. Never a head coach or an administrator, and
  never the administrator's powers;
* the right to do it is the resource ``staff.appoint`` ("write"), which the administrator
  switches off per person or per role in the rights matrix;
* the appointee's rights: the role's defaults of the club, never wider than the
  appointer's own level for each resource (``caps``, applied when the invitation is
  accepted and checked on every narrowing). Wider rights come only from the
  administrator, in the matrix;
* when the administrator lowers the appointer's level (his own level, a preset, the
  role's default), the appointees' levels above it come down to it (``clamp_appointees``,
  in the administrator's name): a helper never has more than his coach;
* a coach has at most ``MAX_ACTIVE_INVITES`` invitations waiting at once (not accepted,
  not revoked, not expired); the administrator is not limited;
* when the appointer is switched off, deleted, taken out of the club or given a lower
  role, his appointees stay as they are and the club's administrators are told
  (``AppointerLeft``) to review them.

Only a person of the coach tier without the administrator's powers appoints this way: an
administrator invites anybody from the users page (and is recorded as the appointer too).
"""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.core.audit.service import record
from app.core.db import utcnow
from app.core.errors import ValidationFailed
from app.core.events.bus import DomainEvent, bus
from app.core.models import ClubRole, Invitation, PermissionGrant, Role, User, UserClub
from app.core.modules.registry import ModuleAccess
from app.core.rbac.defaults import club_levels, load_rights, role_level
from app.core.rbac.permissions import Level, Resource, resources

APPOINT = "staff.appoint"

# The invitations a coach may have waiting at once (owner's decision). A module-level
# constant on purpose: the settings are not the place for a rule of the appointing.
MAX_ACTIVE_INVITES = 10
TOO_MANY_INVITES = "invite.error.too_many_active"

# The reasons ``AppointerLeft`` gives.
LEFT_DEACTIVATED = "deactivated"
LEFT_DELETED = "deleted"
LEFT_DEMOTED = "demoted"
LEFT_REMOVED = "removed"

# The staff roles by rank: a change to a lower one is a demotion.
_RANK: dict[ClubRole, int] = {
    ClubRole.ADMIN: 3,
    ClubRole.HEAD_COACH: 2,
    ClubRole.COACH: 1,
    ClubRole.ASSISTANT: 0,
    ClubRole.RECEPTION: 0,
}


@dataclass(frozen=True, kw_only=True)
class AppointerLeft(DomainEvent):
    """An appointer was switched off, deleted, taken out of the club or demoted; the
    people he appointed (``helper_ids``) stay active and the administrators review
    them."""

    user_id: str
    reason: str
    helper_ids: tuple[str, ...]


SCOPE: dict[ClubRole, tuple[ClubRole, ...]] = {
    ClubRole.HEAD_COACH: (ClubRole.COACH, ClubRole.ASSISTANT),
    ClubRole.COACH: (ClubRole.ASSISTANT,),
}


def scope_of(role: ClubRole | None) -> tuple[ClubRole, ...]:
    """The roles a person of ``role`` may appoint."""
    return SCOPE.get(role, ()) if role is not None else ()


def appointer(db: Session, club_id: str, user_id: str | None) -> UserClub | None:
    """The membership of a person who may use the appointing at all: an active account
    of the coach tier in the club, without the administrator's powers, with "write" on
    ``staff.appoint`` (and its module switched on)."""
    if not user_id:
        return None
    user = db.get(User, user_id)
    if user is None or not user.is_active or user.deleted_at is not None or user.is_superadmin:
        return None
    membership = db.get(UserClub, (user_id, club_id))
    if membership is None or membership.role != Role.COACH.value or membership.admin_rights:
        return None
    res = resources.get(APPOINT)
    if res is None or not ModuleAccess(db, club_id).is_enabled(res.module, Role.COACH):
        return None
    rights = load_rights(db, club_id, user_id)
    if rights is None or rights.level(APPOINT) != Level.WRITE:
        return None
    return membership


def records_appointer(db: Session, club_id: str, user_id: str | None) -> bool:
    """Is ``user_id`` named as the appointer of somebody he brings in on the
    administrator's path (the users page, an administrator's invitation)? Not a
    coach-tier person acting with the administrator's powers: what he brings in that way
    is no «Моя команда» of his, so losing the powers leaves his own team as it is."""
    if not user_id:
        return False
    user = db.get(User, user_id)
    if user is not None and user.is_superadmin:
        return True
    membership = db.get(UserClub, (user_id, club_id))
    return not (
        membership is not None and membership.role == Role.COACH.value and membership.admin_rights
    )


def may_appoint(db: Session, club_id: str, user_id: str | None, role: ClubRole | str) -> bool:
    """May the person appoint (invite, narrow, remove) somebody of ``role`` now?"""
    membership = appointer(db, club_id, user_id)
    if membership is None:
        return False
    try:
        wanted = ClubRole(role)
    except ValueError:
        return False
    return wanted in scope_of(membership.club_role_enum)


def appointable_resources() -> list[Resource]:
    """Every resource a coach-tier person can hold (all registered modules)."""
    return [r for r in resources.all() if not r.admin_only]


def caps(db: Session, club_id: str, appointer_id: str, role: ClubRole) -> dict[str, Level]:
    """The widest level an appointee of ``role`` may have from this appointer, by
    resource: the role's default of the club, lowered to the appointer's own level."""
    rights = load_rights(db, club_id, appointer_id)
    changed = club_levels(db, club_id, role)
    out: dict[str, Level] = {}
    for res in appointable_resources():
        default = role_level(role, res.key, changed)
        own = rights.level(res.key) if rights is not None else Level.NONE
        out[res.key] = own if own.rank < default.rank else default
    return out


def apply_caps(db: Session, club_id: str, appointer_id: str, member: UserClub) -> None:
    """The new member's own levels where the appointer has less than the role's default
    (the appointee never gets more than the appointer). The caller commits; the audit
    hook writes each level."""
    role = member.club_role_enum
    changed = club_levels(db, club_id, role)
    for key, cap in caps(db, club_id, appointer_id, role).items():
        if cap == role_level(role, key, changed):
            continue
        db.add(
            PermissionGrant(
                club_id=club_id,
                user_id=member.user_id,
                resource=key,
                level=cap.value,
                updated_by=appointer_id,
            )
        )


def own_grant(db: Session, club_id: str, user_id: str, resource_key: str) -> PermissionGrant | None:
    return db.scalar(
        select(PermissionGrant).where(
            PermissionGrant.club_id == club_id,
            PermissionGrant.user_id == user_id,
            PermissionGrant.resource == resource_key,
        )
    )


def clamp_appointees(
    db: Session,
    club_id: str,
    appointer_id: str,
    actor_id: str | None,
    keys: Iterable[str] | None = None,
) -> None:
    """Lower the levels of the people ``appointer_id`` appointed (and of theirs) to his
    own where they are wider. The new levels are the administrator's (``actor_id``): the
    coach lowers them further, never raises them. The caller commits; the audit hook
    writes each level."""
    seen: set[str] = set()
    todo = [appointer_id]
    wanted = list(keys) if keys is not None else [r.key for r in appointable_resources()]
    while todo:
        boss_id = todo.pop()
        if boss_id in seen:
            continue
        seen.add(boss_id)
        db.flush()
        boss = load_rights(db, club_id, boss_id)
        if boss is None:
            continue
        for member in db.scalars(
            select(UserClub).where(
                UserClub.club_id == club_id,
                UserClub.appointed_by == boss_id,
                UserClub.role == Role.COACH.value,
                UserClub.admin_rights.is_(False),
            )
        ):
            rights = load_rights(db, club_id, member.user_id)
            if rights is None:
                continue
            lowered = False
            for key in wanted:
                top = boss.level(key)
                if rights.level(key).rank <= top.rank:
                    continue
                grant = own_grant(db, club_id, member.user_id, key)
                if grant is None:
                    db.add(
                        PermissionGrant(
                            club_id=club_id,
                            user_id=member.user_id,
                            resource=key,
                            level=top.value,
                            updated_by=actor_id,
                        )
                    )
                else:
                    grant.level = top.value
                    grant.updated_by = actor_id
                lowered = True
            if lowered:
                todo.append(member.user_id)


def clamp_club(
    db: Session, club_id: str, actor_id: str | None, keys: Iterable[str] | None = None
) -> None:
    """``clamp_appointees`` for every appointer of the club (a role's default changed)."""
    db.flush()
    for boss_id in db.scalars(
        select(UserClub.appointed_by)
        .where(UserClub.club_id == club_id, UserClub.appointed_by.is_not(None))
        .distinct()
    ):
        if boss_id:
            clamp_appointees(db, club_id, boss_id, actor_id, keys)


def active_invites(db: Session, club_id: str, user_id: str) -> int:
    """The staff invitations ``user_id`` issued in the club that still wait: not
    accepted, not revoked, not expired (a cabinet's invitations are not counted), to a
    role he still appoints: one he no longer may (a head coach made a coach) does not
    work, nor can he revoke it, so it takes no place."""
    membership = db.get(UserClub, (user_id, club_id))
    scope = [r.value for r in scope_of(membership.club_role_enum if membership else None)]
    if not scope:
        return 0
    return int(
        db.scalar(
            select(func.count())
            .select_from(Invitation)
            .where(
                Invitation.club_id == club_id,
                Invitation.created_by == user_id,
                Invitation.role == Role.COACH.value,
                Invitation.club_role.in_(scope),
                Invitation.accepted_at.is_(None),
                Invitation.revoked_at.is_(None),
                Invitation.expires_at > utcnow(),
            )
        )
        or 0
    )


def check_invite_limit(db: Session, club_id: str, user_id: str) -> None:
    """Refuse one more waiting invitation of a coach at ``MAX_ACTIVE_INVITES``."""
    if active_invites(db, club_id, user_id) >= MAX_ACTIVE_INVITES:
        raise ValidationFailed({"_": TOO_MANY_INVITES})


def is_demotion(old: ClubRole | None, new: ClubRole | None) -> bool:
    """Is ``new`` a lower staff role than ``old``? (Out of the staff: a demotion too.)"""
    if old is None or old not in _RANK:
        return False
    return new is None or new not in _RANK or _RANK[new] < _RANK[old]


def active_appointees(db: Session, club_id: str, user_id: str) -> list[str]:
    """The active staff accounts of the club ``user_id`` appointed, by name."""
    return list(
        db.scalars(
            select(User.id)
            .join(UserClub, UserClub.user_id == User.id)
            .where(
                UserClub.club_id == club_id,
                UserClub.appointed_by == user_id,
                UserClub.role.in_([Role.ADMIN.value, Role.COACH.value]),
                User.id != user_id,
                User.is_active.is_(True),
                User.deleted_at.is_(None),
            )
            .order_by(User.display_name, User.id)
        )
    )


def release_appointees(db: Session, club_id: str, user_id: str) -> list[str]:
    """An administrator brought down to the coach tier does not take the people he
    appointed as an administrator into «Моя команда»: their ``appointed_by`` is cleared
    (in this club), their levels stay as they are. Audited as ``appointees_released``;
    the caller commits. Returns the members released."""
    released = list(
        db.scalars(
            select(UserClub).where(
                UserClub.club_id == club_id,
                UserClub.appointed_by == user_id,
                UserClub.user_id != user_id,
            )
        )
    )
    for member in released:
        member.appointed_by = None
    ids = sorted(m.user_id for m in released)
    if ids:
        record(
            db,
            "appointees_released",
            "user",
            user_id,
            changes={"appointees": ids},
            club_id=club_id,
        )
    return ids


def appointer_left(
    db: Session, club_id: str, user_id: str, actor_id: str | None, reason: str
) -> None:
    """Tell the club's administrators (``AppointerLeft``, after the commit) that the
    people ``user_id`` appointed stay active without him. Nothing without appointees."""
    helpers = active_appointees(db, club_id, user_id)
    if helpers:
        bus.publish(
            db,
            AppointerLeft(
                club_id=club_id,
                actor_id=actor_id,
                user_id=user_id,
                reason=reason,
                helper_ids=tuple(helpers),
            ),
        )


def appointer_gone(db: Session, user_id: str, actor_id: str | None, reason: str) -> None:
    """``appointer_left`` in every club where ``user_id`` is of the coach tier: the
    account is switched off or deleted, which is so in all his clubs, and each club's
    administrators review their own helpers of his."""
    for club_id in list(
        db.scalars(
            select(UserClub.club_id)
            .where(UserClub.user_id == user_id, UserClub.role == Role.COACH.value)
            .order_by(UserClub.club_id)
        )
    ):
        appointer_left(db, club_id, user_id, actor_id, reason)
