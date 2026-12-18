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
  in the administrator's name): a helper never has more than his coach.

Only a person of the coach tier without the administrator's powers appoints this way: an
administrator invites anybody from the users page.
"""

from __future__ import annotations

from collections.abc import Iterable

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.models import ClubRole, PermissionGrant, Role, User, UserClub
from app.core.modules.registry import ModuleAccess
from app.core.rbac.defaults import club_levels, load_rights, role_level
from app.core.rbac.permissions import Level, Resource, resources

APPOINT = "staff.appoint"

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
