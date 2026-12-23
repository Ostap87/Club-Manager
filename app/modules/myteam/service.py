"""A coach's own helpers ("Моя команда", owner's decision Q2-6).

The rules live in core (``app.core.rbac.appoint``) because the invitations need them
too; this is the page of the coach: who he appointed, the invitations he issued, the
narrowing of an appointee's rights and the removal from the club (soft: the account is
switched off, never deleted).

A coach manages only the people he appointed himself (``UserClub.appointed_by``) and only
while their role is one he appoints and they have no administrator's powers.
"""

from __future__ import annotations

from dataclasses import dataclass, field

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.core.audit.service import record
from app.core.auth.account_lock import hold_account, let_go_on_refusal
from app.core.auth.service import AuthService
from app.core.config import Settings
from app.core.context import Actor
from app.core.db import utcnow
from app.core.errors import ValidationFailed
from app.core.invitations.service import InvitationService
from app.core.models import (
    STAFF_CLUB_ROLES,
    ClubRole,
    Invitation,
    PermissionGrant,
    Role,
    User,
    UserClub,
)
from app.core.modules.registry import ModuleAccess, registry
from app.core.rbac.appoint import (
    APPOINT,
    LEFT_REMOVED,
    appointer,
    appointer_left,
    caps,
    own_grant,
    scope_of,
)
from app.core.rbac.defaults import Rights, club_levels, load_rights, role_level, valid_level
from app.core.rbac.permissions import Level, Resource
from app.core.rbac.service import PermissionDenied, PermissionService

MODULE = "myteam"
PATH = "/my-team"

NOT_ALLOWED = "myteam.error.not_allowed"
NOT_YOURS = "myteam.error.not_yours"
OUT_OF_SCOPE = "myteam.error.role_out_of_scope"
TOO_WIDE = "myteam.error.too_wide"
OTHER_CLUBS = "myteam.error.other_clubs"


@dataclass
class LevelRow:
    resource: Resource
    module_label: str
    level: Level  # what the person has now
    cap: Level  # the widest the coach may give
    own: bool  # the person's own level (not the role's default)

    @property
    def choices(self) -> list[Level]:
        """The levels the coach may choose: up to the cap, and the current one even when
        the administrator gave more (keeping it is no widening)."""
        out = [lvl for lvl in self.resource.levels if lvl.rank <= self.cap.rank]
        if self.level not in out:
            out.append(self.level)
        return out


@dataclass
class Appointee:
    user: User
    membership: UserClub
    manageable: bool  # still of a role the coach appoints, without the admin's powers
    narrowed: list[str] = field(default_factory=list)  # resources with their own level

    @property
    def role(self) -> ClubRole:
        return self.membership.club_role_enum


class AppointService:
    def __init__(self, db: Session, actor: Actor, settings: Settings) -> None:
        # The administrator invites anybody from the users page; this page is the coach's.
        if actor.role != Role.COACH or actor.club_id is None or actor.user_id is None:
            raise PermissionDenied(APPOINT, NOT_ALLOWED)
        self.db = db
        self.actor = actor
        self.settings = settings
        self.club_id: str = actor.club_id
        self.user_id: str = actor.user_id
        self.perms = PermissionService(db, actor)
        membership = db.get(UserClub, (actor.user_id, actor.club_id))
        self.role = membership.club_role_enum if membership is not None else None
        self.scope = scope_of(self.role)

    # ---- who may do what ------------------------------------------------------------

    def require_read(self) -> None:
        self.perms.require(f"{APPOINT}.read")

    def require_write(self) -> None:
        self.perms.require(f"{APPOINT}.update")
        if not self.can_write:
            raise PermissionDenied(APPOINT, NOT_ALLOWED)

    @property
    def can_write(self) -> bool:
        return bool(self.scope) and appointer(self.db, self.club_id, self.user_id) is not None

    def _manageable(self, membership: UserClub) -> bool:
        return (
            membership.role == Role.COACH.value
            and not membership.admin_rights
            and membership.club_role_enum in self.scope
        )

    # ---- the list -------------------------------------------------------------------

    def appointees(self) -> list[Appointee]:
        rows = self.db.execute(
            select(User, UserClub)
            .join(UserClub, UserClub.user_id == User.id)
            .where(
                UserClub.club_id == self.club_id,
                UserClub.appointed_by == self.user_id,
                User.deleted_at.is_(None),
                User.is_superadmin.is_(False),
                User.id != self.user_id,
            )
            .order_by(User.display_name)
        ).all()
        out = []
        for user, membership in rows:
            rights = load_rights(self.db, self.club_id, user.id)
            out.append(
                Appointee(
                    user,
                    membership,
                    self._manageable(membership),
                    sorted(rights.own) if rights is not None else [],
                )
            )
        return out

    def appointee(self, user_id: str) -> Appointee:
        """A person the coach may manage. Not in the club (or the super-administrator):
        404; somebody else's helper,
        or no longer of a role he appoints: 403."""
        row = self.db.execute(
            select(User, UserClub)
            .join(UserClub, UserClub.user_id == User.id)
            .where(UserClub.club_id == self.club_id, User.id == user_id, User.deleted_at.is_(None))
        ).first()
        # The super-administrator is never shown, not even as somebody else's.
        if row is None or row[0].is_superadmin:
            raise LookupError(user_id)
        user, membership = row
        if (
            membership.appointed_by != self.user_id
            or user.id == self.user_id
            or not self._manageable(membership)
        ):
            raise PermissionDenied(APPOINT, NOT_YOURS)
        return Appointee(user, membership, True)

    def waiting(self) -> list[Invitation]:
        return InvitationService(self.db, self.settings).waiting_appointed(self.actor)

    def can_handle(self, inv: Invitation) -> bool:
        """May the coach renew or revoke the invitation now (a head coach made a coach
        is no longer the one to renew his coach invitations)?"""
        return self.can_write and inv.invited_role in self.scope

    # ---- inviting -------------------------------------------------------------------

    def invite(self, role: str, display_name: str) -> tuple[Invitation, str]:
        self.require_write()
        try:
            wanted = ClubRole(role)
        except ValueError:
            raise ValidationFailed({"role": "validation.invalid_choice"}) from None
        if wanted not in self.scope:
            if wanted in STAFF_CLUB_ROLES:
                # A head coach, an administrator, or a coach asked for by a coach.
                raise PermissionDenied(APPOINT, OUT_OF_SCOPE)
            raise ValidationFailed({"role": "validation.invalid_choice"})
        return InvitationService(self.db, self.settings).create(
            self.actor, role=wanted.value, display_name=display_name, appointing=True
        )

    def renew(self, invitation_id: str) -> tuple[Invitation, str]:
        self.require_write()
        return InvitationService(self.db, self.settings).renew(
            self.actor, invitation_id, appointing=True
        )

    def revoke(self, invitation_id: str) -> None:
        self.require_write()
        InvitationService(self.db, self.settings).revoke(self.actor, invitation_id, appointing=True)

    # ---- the rights of an appointee ---------------------------------------------------

    def levels(self, person: Appointee) -> list[LevelRow]:
        """The rows of the resources of the club's modules, as the matrix shows them."""
        rights = load_rights(self.db, self.club_id, person.user.id)
        assert rights is not None
        limit = caps(self.db, self.club_id, self.user_id, person.role)
        grants = self._grants(person.user.id)
        access = ModuleAccess(self.db, self.club_id)
        out: list[LevelRow] = []
        for spec in registry.all():
            if not access.is_enabled(spec.name):
                continue
            for res in spec.resources:
                if res.admin_only:
                    continue
                out.append(
                    LevelRow(
                        res,
                        spec.label_key,
                        rights.level(res.key),
                        self._ceiling(
                            person,
                            rights,
                            res.key,
                            grants.get(res.key),
                            limit.get(res.key, Level.NONE),
                        ),
                        rights.is_own(res.key),
                    )
                )
        return out

    def _grants(self, user_id: str) -> dict[str, PermissionGrant]:
        return {
            g.resource: g
            for g in self.db.scalars(
                select(PermissionGrant).where(
                    PermissionGrant.club_id == self.club_id, PermissionGrant.user_id == user_id
                )
            )
        }

    def _admins_level(self, person: Appointee, grant: PermissionGrant | None) -> bool:
        """Is the person's level an administrator's decision? Their own level set by
        somebody else than this coach, or all levels when the administrator turned the
        role's defaults off (a preset)."""
        if not person.membership.inherit_defaults:
            return True
        return grant is not None and grant.updated_by != self.user_id

    def _ceiling(
        self,
        person: Appointee,
        rights: Rights,
        key: str,
        grant: PermissionGrant | None,
        cap: Level,
    ) -> Level:
        """The widest level the coach may set: the cap, and never above an
        administrator's decision (the coach lowers it, never undoes it)."""
        if self._admins_level(person, grant):
            current = rights.level(key)
            return current if current.rank < cap.rank else cap
        return cap

    def narrow(self, user_id: str, resource_key: str, level: str, *, commit: bool = True) -> Level:
        """Set an appointee's level for a resource, never wider than the cap (the role's
        default, lowered to the coach's own level) nor than a level the administrator set.
        Back to the role's default, the coach's own row goes away; an administrator's row
        is only ever lowered, and stays his (it remains the ceiling). A wider level is
        refused (403): only the administrator widens."""
        self.require_write()
        person = self.appointee(user_id)
        _res, lvl = valid_level(resource_key, level)
        rights = load_rights(self.db, self.club_id, person.user.id)
        assert rights is not None
        current = rights.level(resource_key)
        if lvl == current:
            return lvl
        cap = caps(self.db, self.club_id, self.user_id, person.role).get(resource_key, Level.NONE)
        grant = own_grant(self.db, self.club_id, person.user.id, resource_key)
        admins = self._admins_level(person, grant)
        ceiling = current if admins and current.rank < cap.rank else cap
        if lvl.rank > ceiling.rank:
            raise PermissionDenied(APPOINT, TOO_WIDE)
        if admins:
            # Lowered, never removed or re-owned: the administrator's ceiling stays.
            # (Without a row the level is "none" here: nothing to lower.)
            assert grant is not None
            owner = grant.updated_by
            grant.level = lvl.value
            self.db.flush()  # the audit hook writes the change under the coach's name
            grant.updated_by = owner
        else:
            baseline = role_level(
                person.role, resource_key, club_levels(self.db, self.club_id, person.role)
            )
            if lvl == baseline:
                if grant is not None:
                    self.db.delete(grant)
            elif grant is None:
                self.db.add(
                    PermissionGrant(
                        club_id=self.club_id,
                        user_id=person.user.id,
                        resource=resource_key,
                        level=lvl.value,
                        updated_by=self.user_id,
                    )
                )
            else:
                grant.level = lvl.value
                grant.updated_by = self.user_id
        if commit:
            self.db.commit()
        return lvl

    # ---- removal --------------------------------------------------------------------

    @let_go_on_refusal
    def remove(self, user_id: str) -> User:
        """Take the person out of the club: the account is switched off (never deleted),
        their sessions end and their unused invitations stop working. The administrator
        switches it on again from the users page. An account that belongs to other clubs
        too is the administrator's to handle."""
        self.require_write()
        hold_account(self.db, self.appointee(user_id).user)
        person = self.appointee(user_id)
        user = person.user
        clubs = self.db.scalar(
            select(func.count()).select_from(UserClub).where(UserClub.user_id == user.id)
        )
        if (clubs or 0) > 1:
            raise PermissionDenied(APPOINT, OTHER_CLUBS)
        if not user.is_active:
            self.db.rollback()
            return user
        user.is_active = False
        auth = AuthService(self.db, self.settings)
        auth.revoke_all(user.id)
        auth.cancel_resets(user.id)
        for inv in self.db.scalars(
            select(Invitation).where(
                Invitation.club_id == self.club_id,
                Invitation.created_by == user.id,
                Invitation.accepted_at.is_(None),
                Invitation.revoked_at.is_(None),
            )
        ):
            inv.revoked_at = utcnow()
        appointer_left(self.db, self.club_id, user.id, self.user_id, LEFT_REMOVED)
        record(
            self.db,
            "staff_removed",
            "user",
            user.id,
            summary=f"role={person.role.value} removed by {self.actor.display_name} "
            f"({self.user_id})",
        )
        self.db.commit()
        return user
