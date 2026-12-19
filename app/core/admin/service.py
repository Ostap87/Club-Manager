"""Admin use cases: user management, permission matrix, module toggles, audit queries."""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import UTC, date, datetime, time, timedelta
from typing import Any

from sqlalchemy import Select, func, select
from sqlalchemy.orm import Session

from app.core import clock, timezones
from app.core.audit.privacy import AuditEntry, Gettext, default_gettext, visible_entry
from app.core.audit.service import record
from app.core.audit.visibility import visible_to
from app.core.auth.passwords import hash_password, password_policy_errors
from app.core.auth.service import AuthService, normalize_username
from app.core.config import Settings
from app.core.context import Actor
from app.core.db import utcnow
from app.core.errors import ValidationFailed
from app.core.models import (
    STAFF_CLUB_ROLES,
    AuditLog,
    ClubRole,
    Invitation,
    PermissionGrant,
    Role,
    User,
    UserClub,
)
from app.core.modules.registry import ModuleAccess, registry
from app.core.rbac import presets
from app.core.rbac.admin_rights import (
    ADMIN_PREFIX,
    ADMIN_RIGHTS,
    BY_KEY,
    SUPERADMIN_ONLY_MESSAGE,
    own_levels,
)
from app.core.rbac.appoint import (
    LEFT_DEACTIVATED,
    LEFT_DELETED,
    LEFT_DEMOTED,
    appointer_gone,
    appointer_left,
    clamp_appointees,
    is_demotion,
    records_appointer,
    release_appointees,
)
from app.core.rbac.defaults import (
    Rights,
    drop_admin_levels,
    drop_own_levels,
    guard_person,
    load_rights,
    valid_level,
)
from app.core.rbac.permissions import Level, Resource, resources
from app.core.rbac.service import PermissionDenied, SuperadminRequired

MANAGEABLE_ROLES = (Role.ADMIN, Role.COACH)
USERNAME_ALLOWED = set("abcdefghijklmnopqrstuvwxyz0123456789._-")

__all__ = ["ValidationFailed"]


@dataclass
class UserRow:
    user: User
    role: Role  # the access tier
    club_role: ClubRole | None = None  # the role shown and chosen
    # A coach-tier person with the administrator's powers in the club (owner's decision Q8).
    admin_powers: bool = False
    # Who appointed the person (an administrator, or a coach: owner's decision Q2-6);
    # a super-administrator is not named to the others.
    appointed_by: User | None = None

    def __post_init__(self) -> None:
        if self.club_role is None or self.club_role.tier != self.role:
            self.club_role = ClubRole.plain(self.role)

    @property
    def is_admin_level(self) -> bool:
        """An administrator, or a coach with the administrator's powers: only the
        super-administrator changes the account (owner's decision Q8)."""
        return self.role == Role.ADMIN or self.admin_powers


class UserAdminService:
    def __init__(self, db: Session, actor: Actor, settings: Settings) -> None:
        if not actor.is_admin:
            raise PermissionDenied("admin.users")
        assert actor.club_id is not None
        self.db = db
        self.actor = actor
        self.club_id: str = actor.club_id
        self.settings = settings
        # Accounts whose address set_email(commit=False) removed: update() decides.
        self._emails_removed: set[str] = set()

    def roles(self) -> list[str]:
        """The staff roles this administrator may give: an administrator is made only by
        the super-administrator."""
        return [
            r.value for r in STAFF_CLUB_ROLES if r != ClubRole.ADMIN or self.actor.is_superadmin
        ]

    def _superadmin_only(self) -> None:
        if not self.actor.is_superadmin:
            raise SuperadminRequired()

    def list(self, *, include_deleted: bool = False) -> list[UserRow]:
        stmt = (
            select(User, UserClub.role, UserClub.club_role, UserClub.admin_rights)
            .join(UserClub, UserClub.user_id == User.id)
            .where(UserClub.club_id == self.club_id)
            .order_by(User.display_name)
        )
        if not include_deleted:
            stmt = stmt.where(User.deleted_at.is_(None))
        if not self.actor.is_superadmin:
            # The super-administrator is never shown to anyone else (owner's decision Q8).
            stmt = stmt.where(User.is_superadmin.is_(False))
        rows = [
            UserRow(u, Role(r), ClubRole(c), bool(a)) for u, r, c, a in self.db.execute(stmt).all()
        ]
        self._appointers(rows)
        return rows

    def _appointers(self, rows: Sequence[UserRow]) -> None:
        ids = {
            m.user_id: m.appointed_by
            for m in self.db.scalars(
                select(UserClub).where(
                    UserClub.club_id == self.club_id,
                    UserClub.user_id.in_([r.user.id for r in rows]),
                    UserClub.appointed_by.is_not(None),
                )
            )
        }
        if not ids:
            return
        users = {
            u.id: u for u in self.db.scalars(select(User).where(User.id.in_(set(ids.values()))))
        }
        for row in rows:
            by = users.get(ids.get(row.user.id) or "")
            if by is not None and (not by.is_superadmin or self.actor.is_superadmin):
                row.appointed_by = by

    def get(self, user_id: str) -> UserRow:
        """One account of the club; the super-administrator's is not found by anyone else."""
        stmt = (
            select(User, UserClub.role, UserClub.club_role, UserClub.admin_rights)
            .join(UserClub, UserClub.user_id == User.id)
            .where(UserClub.club_id == self.club_id, User.id == user_id)
        )
        if not self.actor.is_superadmin:
            stmt = stmt.where(User.is_superadmin.is_(False))
        row = self.db.execute(stmt).first()
        if row is None:
            raise LookupError(user_id)
        out = UserRow(row[0], Role(row[1]), ClubRole(row[2]), bool(row[3]))
        self._appointers([out])
        return out

    def _validate(self, username: str | None, display_name: str, role: str) -> dict[str, str]:
        errors: dict[str, str] = {}
        if username is not None:
            if not 3 <= len(username) <= 64 or not set(username) <= USERNAME_ALLOWED:
                errors["username"] = "admin.users.error.username_format"
            elif self.db.scalar(select(User.id).where(User.username == username)):
                errors["username"] = "admin.users.error.username_taken"
        if not display_name.strip():
            errors["display_name"] = "validation.required"
        if role not in {r.value for r in STAFF_CLUB_ROLES}:
            errors["role"] = "validation.invalid_choice"
        return errors

    def create(
        self,
        *,
        username: str,
        display_name: str,
        role: str,
        password: str,
        email: str | None = None,
    ) -> User:
        """Create an account in the club. A new administrator needs an e-mail address:
        it is the minimum channel a password reset link goes to."""
        from app.core.auth.email import InvalidEmail, normalize_email

        if role == ClubRole.ADMIN.value:
            self._superadmin_only()
        uname = normalize_username(username)
        errors = self._validate(uname, display_name, role)
        for key in password_policy_errors(
            password, min_length=self.settings.password_min_length, username=uname
        ):
            errors.setdefault("password", key)
        clean_email: str | None = None
        try:
            clean_email = normalize_email(email)
        except InvalidEmail:
            errors["email"] = "auth.email.invalid"
        else:
            if clean_email is None and role == Role.ADMIN.value:
                errors["email"] = "admin.users.error.email_required"
        if errors:
            raise ValidationFailed(errors)
        user = User(
            username=uname,
            display_name=display_name.strip(),
            password_hash=hash_password(password),
            must_change_password=True,
            email=clean_email,
        )
        self.db.add(user)
        self.db.flush()
        membership = UserClub(user_id=user.id, club_id=self.club_id)
        membership.set_club_role(role)
        # The administrator is the appointer, as of a person he invites; a coach acting
        # with the administrator's powers is not (roles.md §9.1).
        if records_appointer(self.db, self.club_id, self.actor.user_id):
            membership.appointed_by = self.actor.user_id
        self.db.add(membership)
        self.db.commit()
        return user

    def _admin_count(self) -> int:
        return int(
            self.db.scalar(
                select(func.count())
                .select_from(UserClub)
                .join(User, User.id == UserClub.user_id)
                .where(
                    UserClub.club_id == self.club_id,
                    UserClub.role == Role.ADMIN.value,
                    User.is_active.is_(True),
                    User.deleted_at.is_(None),
                )
            )
            or 0
        )

    def _guard_admin_removal(self, row: UserRow) -> None:
        if row.user.id == self.actor.user_id:
            raise ValidationFailed({"_": "admin.users.error.self"})
        if row.user.is_superadmin and not self.actor.is_superadmin:
            raise ValidationFailed({"_": "admin.users.error.superadmin"})
        if row.role == Role.ADMIN and self._admin_count() <= 1:
            raise ValidationFailed({"_": "admin.users.error.last_admin"})

    def update(self, user_id: str, *, display_name: str, role: str, is_active: bool) -> User:
        """``role``: one of ``STAFF_CLUB_ROLES``. A change between staff roles drops the
        person's own levels: the new role's defaults apply (``rbac.defaults``)."""
        row = self.get(user_id)
        assert row.club_role is not None
        if row.role not in MANAGEABLE_ROLES:
            # A cabinet account stays what it is: it is given and taken away where the
            # athlete is, and parent or athlete follows its links, not a choice here.
            role = row.club_role.value
            errors = self._validate(None, display_name, ClubRole.COACH.value)
        else:
            errors = self._validate(None, display_name, role)
        if row.is_admin_level:
            if role != row.club_role.value or row.user.is_active != is_active:
                self._superadmin_only()  # demoting, deactivating or reactivating
        elif role == ClubRole.ADMIN.value:
            self._superadmin_only()  # promoting
        stays_admin = role == Role.ADMIN.value or row.user.is_superadmin
        email_removed = row.user.id in self._emails_removed
        if stays_admin and not row.user.email and (row.role != Role.ADMIN or email_removed):
            # A new administrator needs an address, and an administrator's address is
            # replaced, not removed (an older administrator without one keeps the hint).
            errors["email"] = "admin.users.error.email_required"
        if errors:
            raise ValidationFailed(errors)
        demoting = row.role == Role.ADMIN and role != Role.ADMIN.value
        if demoting or (row.user.is_active and not is_active):
            self._guard_admin_removal(row)
        left: str | None = None
        if row.user.is_active and not is_active:
            left = LEFT_DEACTIVATED
        elif (
            row.role == Role.COACH
            and row.user.is_active
            and is_demotion(row.club_role, ClubRole(role))
        ):
            left = LEFT_DEMOTED
        row.user.display_name = display_name.strip()
        row.user.is_active = is_active
        membership = self.db.get(UserClub, (row.user.id, self.club_id))
        assert membership is not None
        if role != membership.club_role:
            if ClubRole(role).tier == Role.COACH or row.role == Role.COACH:
                drop_own_levels(self.db, self.club_id, membership)
            membership.set_club_role(role)
            if demoting:
                # What he appointed as an administrator is not his «Моя команда».
                release_appointees(self.db, self.club_id, row.user.id)
            clamp_appointees(self.db, self.club_id, row.user.id, self.actor.user_id)
        if demoting:
            drop_admin_levels(self.db, self.club_id, row.user.id)
        if not is_active:
            AuthService(self.db, self.settings).revoke_all(row.user.id)
            AuthService(self.db, self.settings).cancel_resets(row.user.id)
        if demoting or not is_active:
            self._cancel_invitations(row.user.id)
        if left == LEFT_DEACTIVATED:
            # Switched off in all his clubs: each club's administrators review his
            # helpers there (roles.md §9.1). An account already off was told of before.
            appointer_gone(self.db, row.user.id, self.actor.user_id, left)
        elif left is not None:
            # His helpers stay active; the administrators review them (roles.md §9.1).
            appointer_left(self.db, self.club_id, row.user.id, self.actor.user_id, left)
        self.db.commit()
        return row.user

    def _cancel_invitations(self, user_id: str) -> None:
        """Invitations nobody used yet, issued by somebody who is no longer an active
        administrator of the club, stop working."""
        for inv in self.db.scalars(
            select(Invitation).where(
                Invitation.club_id == self.club_id,
                Invitation.created_by == user_id,
                Invitation.accepted_at.is_(None),
                Invitation.revoked_at.is_(None),
            )
        ):
            inv.revoked_at = utcnow()

    def reset_password(self, user_id: str, password: str) -> None:
        row = self.get(user_id)
        if row.user.is_superadmin and not self.actor.is_superadmin:
            raise ValidationFailed({"_": "admin.users.error.superadmin"})
        if row.is_admin_level:
            self._superadmin_only()  # a password of an administrator opens their powers
        errs = password_policy_errors(
            password, min_length=self.settings.password_min_length, username=row.user.username
        )
        if errs:
            raise ValidationFailed({"password": errs[0]})
        row.user.password_hash = hash_password(password)
        row.user.must_change_password = True
        AuthService(self.db, self.settings).revoke_all(row.user.id)
        AuthService(self.db, self.settings).cancel_resets(row.user.id)
        record(self.db, "password_reset", "user", row.user.id)
        self.db.commit()

    def set_email(self, user_id: str, raw: str | None, *, commit: bool = True) -> str | None:
        """Set the account's e-mail address. Returns the previous address when it changed
        (the caller tells it), otherwise None. A super-admin's address is changed only by
        a super-admin: the address is where a password reset link goes. An administrator's
        or a super-admin's address can be replaced, not removed. With
        ``commit=False`` the change waits for the caller's commit (the user form checks
        the address before it saves anything else)."""
        from app.core.auth.email import InvalidEmail, normalize_email

        row = self.get(user_id)
        try:
            email = normalize_email(raw)
        except InvalidEmail as e:
            raise ValidationFailed({"email": "auth.email.invalid"}) from e
        if email == row.user.email:
            return None
        if row.user.is_superadmin and not self.actor.is_superadmin:
            raise ValidationFailed({"_": "admin.users.error.superadmin"})
        if row.is_admin_level and row.user.id != self.actor.user_id:
            self._superadmin_only()  # the reset link of an administrator goes there
        if email is None and commit and (row.role == Role.ADMIN or row.user.is_superadmin):
            # The address is the minimum way an administrator gets a reset link back.
            # With commit=False, update() checks it against the role after the change.
            raise ValidationFailed({"email": "admin.users.error.email_required"})
        old = row.user.email
        row.user.email = email
        if email is None:
            self._emails_removed.add(row.user.id)
        AuthService(self.db, self.settings).cancel_resets(row.user.id)
        if commit:
            self.db.commit()
        return old

    def session_count(self, user_id: str) -> int:
        return len(AuthService(self.db, self.settings).sessions(user_id))

    def revoke_sessions(self, user_id: str) -> int:
        """Sign the user out everywhere (lost phone, shared computer). The administrator's
        own sessions end from "password and security", where the current one is kept."""
        row = self.get(user_id)
        if row.user.id == self.actor.user_id:
            raise ValidationFailed({"_": "admin.users.error.self"})
        if row.user.is_superadmin and not self.actor.is_superadmin:
            raise ValidationFailed({"_": "admin.users.error.superadmin"})
        if row.is_admin_level:
            self._superadmin_only()
        auth = AuthService(self.db, self.settings)
        count = len(auth.sessions(row.user.id))
        auth.revoke_all(row.user.id)
        record(self.db, "session_revoked", "user", row.user.id, summary=f"all={count}")
        self.db.commit()
        return count

    def soft_delete(self, user_id: str) -> None:
        row = self.get(user_id)
        if row.is_admin_level:
            self._superadmin_only()
        self._guard_admin_removal(row)
        was_active = row.user.is_active
        row.user.deleted_at = utcnow()
        row.user.is_active = False
        AuthService(self.db, self.settings).revoke_all(row.user.id)
        AuthService(self.db, self.settings).cancel_resets(row.user.id)
        self._cancel_invitations(row.user.id)
        if was_active:
            # An account already switched off (or deleted) was told of then.
            appointer_gone(self.db, row.user.id, self.actor.user_id, LEFT_DELETED)
        self.db.commit()

    def restore(self, user_id: str) -> None:
        row = self.get(user_id)
        if row.is_admin_level:
            self._superadmin_only()
        row.user.deleted_at = None
        row.user.is_active = True
        self.db.commit()


@dataclass
class MatrixRow:
    resource: Resource
    module_label_key: str


class PermissionMatrixService:
    def __init__(self, db: Session, actor: Actor) -> None:
        if not actor.is_admin:
            raise PermissionDenied("admin.permissions")
        assert actor.club_id is not None
        self.db = db
        self.actor = actor
        self.club_id: str = actor.club_id

    def rows(self) -> list[MatrixRow]:
        access = ModuleAccess(self.db, self.club_id)
        out: list[MatrixRow] = []
        for spec in registry.all():
            if not access.is_enabled(spec.name):
                continue
            out.extend(MatrixRow(r, spec.label_key) for r in spec.resources if not r.admin_only)
        return out

    def coaches(self) -> list[User]:
        """Everybody of the coach tier: head coaches, coaches and assistants."""
        return list(
            self.db.scalars(
                select(User)
                .join(UserClub, UserClub.user_id == User.id)
                .where(
                    UserClub.club_id == self.club_id,
                    UserClub.role == Role.COACH.value,
                    User.deleted_at.is_(None),
                )
                .order_by(User.display_name)
            )
        )

    def rights(self, users: list[User]) -> dict[str, Rights]:
        """Each person's levels as the matrix shows them: own, or the role's default."""
        out: dict[str, Rights] = {}
        for user in users:
            found = load_rights(self.db, self.club_id, user.id)
            if found is not None:
                out[user.id] = found
        return out

    def grants(self) -> dict[tuple[str, str], Level]:
        rows = self.db.scalars(
            select(PermissionGrant).where(
                PermissionGrant.club_id == self.club_id,
                PermissionGrant.resource.not_like(ADMIN_PREFIX + "%"),
            )
        )
        return {(g.user_id, g.resource): Level(g.level) for g in rows}

    def set_level(self, user_id: str, resource_key: str, level: str) -> Level:
        _res, lvl = valid_level(resource_key, level)
        membership = self.db.get(UserClub, (user_id, self.club_id))
        if membership is None or membership.role != Role.COACH.value:
            raise ValidationFailed({"user": "admin.permissions.error.not_coach"})
        guard_person(self.actor, membership)
        grant = self.db.scalar(
            select(PermissionGrant).where(
                PermissionGrant.club_id == self.club_id,
                PermissionGrant.user_id == user_id,
                PermissionGrant.resource == resource_key,
            )
        )
        if grant is None:
            grant = PermissionGrant(
                club_id=self.club_id, user_id=user_id, resource=resource_key, level=lvl.value
            )
            self.db.add(grant)
        elif grant.level != lvl.value:
            grant.level = lvl.value
        grant.updated_by = self.actor.user_id
        clamp_appointees(self.db, self.club_id, user_id, self.actor.user_id, [resource_key])
        self.db.commit()
        return lvl

    def apply_preset(self, user_id: str, preset_key: str) -> dict[str, Level]:
        """Replace all levels of one coach with a ready-made set (see ``rbac.presets``).
        Each changed grant is audited as usual, plus one entry naming the preset.

        Deprecated by the roles (owner's decision Q2): the levels become the person's
        own, and the role's defaults stop applying to them (no level means none, as the
        preset says)."""
        preset = presets.get(preset_key)
        if preset is None:
            raise ValidationFailed({"preset": "validation.invalid_choice"})
        membership = self.db.get(UserClub, (user_id, self.club_id))
        if membership is None or membership.role != Role.COACH.value:
            raise ValidationFailed({"user": "admin.permissions.error.not_coach"})
        guard_person(self.actor, membership)
        existing = {
            g.resource: g
            for g in self.db.scalars(
                select(PermissionGrant).where(
                    PermissionGrant.club_id == self.club_id,
                    PermissionGrant.user_id == user_id,
                    PermissionGrant.resource.not_like(ADMIN_PREFIX + "%"),
                )
            )
        }
        out: dict[str, Level] = {}
        for row in self.rows():
            level = presets.level_for(preset, row.resource)
            out[row.resource.key] = level
            grant = existing.get(row.resource.key)
            if grant is None:
                if level == Level.NONE:
                    continue  # no grant already means "none"
                grant = PermissionGrant(
                    club_id=self.club_id,
                    user_id=user_id,
                    resource=row.resource.key,
                    level=level.value,
                )
                self.db.add(grant)
            elif grant.level != level.value:
                grant.level = level.value
            else:
                continue
            grant.updated_by = self.actor.user_id
        # Grants for resources that are not in the matrix right now (a module switched
        # off for the club): the preset replaces them too, or they would silently come
        # back when the module is enabled again.
        for key, grant in existing.items():
            if key in out:
                continue
            res = resources.get(key)
            known = res is not None and not res.admin_only
            level = presets.level_for(preset, res) if known and res else Level.NONE
            if grant.level != level.value:
                grant.level = level.value
                grant.updated_by = self.actor.user_id
        membership.inherit_defaults = False
        record(self.db, "permission_preset", "user", user_id, summary=preset.key)
        clamp_appointees(self.db, self.club_id, user_id, self.actor.user_id)
        self.db.commit()
        return out


class ModuleToggleService:
    ROLES = ("*", Role.COACH.value, Role.ATHLETE.value)

    def __init__(self, db: Session, actor: Actor) -> None:
        if not actor.is_admin:
            raise PermissionDenied("admin.modules")
        assert actor.club_id is not None
        self.db = db
        self.access = ModuleAccess(db, actor.club_id)

    def state(self) -> list[dict[str, Any]]:
        out = []
        for spec in registry.all():
            if not spec.toggleable:
                continue
            settings = self.access._load()
            out.append(
                {
                    "name": spec.name,
                    "label_key": spec.label_key,
                    "roles": {r: settings.get((spec.name, r), True) for r in self.ROLES},
                }
            )
        return out

    def set(self, module: str, role: str, enabled: bool) -> None:
        spec = registry.get(module)
        if spec is None or not spec.toggleable or role not in self.ROLES:
            raise ValidationFailed({"module": "validation.invalid_choice"})
        self.access.set(module, role, enabled)
        self.db.commit()


@dataclass
class AuditFilter:
    entity_type: str | None = None
    entity_id: str | None = None
    action: str | None = None
    actor_id: str | None = None
    date_from: date | None = None
    date_to: date | None = None


class AuditQueryService:
    PAGE_SIZE = 50

    def __init__(self, db: Session, actor: Actor, gettext: Gettext | None = None) -> None:
        if not actor.is_admin:
            raise PermissionDenied("admin.audit")
        self.db = db
        self.actor = actor
        self.club_id = actor.club_id
        self.gettext = gettext or default_gettext()

    def query(self, f: AuditFilter, page: int = 1) -> tuple[list[AuditEntry], int]:
        """One page of entries, newest first, with the private fields masked (also in
        old rows that still hold their values; see ``app/core/audit/privacy.py``)."""
        stmt = self.statement(f)
        total = int(self.db.scalar(select(func.count()).select_from(stmt.subquery())) or 0)
        rows = self.db.scalars(
            stmt.order_by(AuditLog.created_at.desc(), AuditLog.id.desc())
            .limit(self.PAGE_SIZE)
            .offset((max(page, 1) - 1) * self.PAGE_SIZE)
        ).all()
        superadmin = self.actor.is_superadmin
        return [visible_entry(r, self.gettext, superadmin=superadmin) for r in rows], total

    def statement(self, f: AuditFilter) -> Select[AuditLog]:
        """The entries of the club the viewer may see that match ``f``, unordered: the
        page and the CSV export (``app/core/audit/export.py``) read the same rows."""
        stmt = select(AuditLog).where(
            (AuditLog.club_id == self.club_id) | AuditLog.club_id.is_(None),
            # Nothing about the super-administrator for anyone else (visibility.py).
            visible_to(self.db, self.actor),
        )
        if f.entity_type:
            stmt = stmt.where(AuditLog.entity_type == f.entity_type)
        if f.entity_id:
            stmt = stmt.where(AuditLog.entity_id == f.entity_id)
        if f.action:
            stmt = stmt.where(AuditLog.action == f.action)
        if f.actor_id:
            stmt = stmt.where(AuditLog.actor_id == f.actor_id)
        if f.date_from:
            stmt = stmt.where(AuditLog.created_at >= self._day_start(f.date_from))
        if f.date_to:
            stmt = stmt.where(AuditLog.created_at < self._day_start(f.date_to + timedelta(days=1)))
        return stmt

    def _day_start(self, day: date) -> datetime:
        """The moment the day begins in the club. The dates of the filter are the club's
        days, as the page prints them; the rows hold moments in UTC."""
        zone = (
            clock.club_timezone(self.db, self.club_id)
            if self.club_id
            else timezones.installation_zone()
        )
        return datetime.combine(day, time.min, tzinfo=zone).astimezone(UTC)

    def entity_types(self) -> list[str]:
        return list(
            self.db.scalars(select(AuditLog.entity_type).distinct().order_by(AuditLog.entity_type))
        )


@dataclass
class AdminPerson:
    """A person with the administrator's powers in the club, and their admin rights."""

    user: User
    club_role: ClubRole
    levels: dict[str, Level]
    own: set[str]


class AdminRightsService:
    """The administrators' rights in the admin area, and which coach-tier people of the
    club have the administrator's powers: the super-administrator's alone (owner's
    decision Q8). Every change is a ``permission_grant`` or ``user_club`` row, both
    audited."""

    def __init__(self, db: Session, actor: Actor, settings: Settings | None = None) -> None:
        if not actor.is_superadmin:
            raise PermissionDenied("admin.rights", SUPERADMIN_ONLY_MESSAGE)
        assert actor.club_id is not None
        self.db = db
        self.actor = actor
        self.club_id: str = actor.club_id
        self.settings = settings

    def _membership(self, user_id: str) -> tuple[User, UserClub]:
        row = self.db.execute(
            select(User, UserClub)
            .join(UserClub, UserClub.user_id == User.id)
            .where(
                UserClub.club_id == self.club_id,
                User.id == user_id,
                User.deleted_at.is_(None),
            )
        ).first()
        if row is None:
            raise LookupError(user_id)
        return row[0], row[1]

    def _admin(self, user_id: str) -> UserClub:
        """The membership of a person whose admin rights may be set."""
        user, membership = self._membership(user_id)
        if user.is_superadmin or membership.tier != Role.ADMIN:
            raise ValidationFailed({"user_id": "admin.rights.error.not_admin"})
        return membership

    def people(self) -> list[AdminPerson]:
        rows = self.db.execute(
            select(User, UserClub)
            .join(UserClub, UserClub.user_id == User.id)
            .where(
                UserClub.club_id == self.club_id,
                User.deleted_at.is_(None),
                User.is_superadmin.is_(False),
            )
            .order_by(User.display_name)
        ).all()
        out = []
        for user, membership in rows:
            if membership.tier != Role.ADMIN:
                continue
            own = own_levels(self.db, self.club_id, user.id)
            levels = {r.key: own.get(r.key, r.default) for r in ADMIN_RIGHTS}
            out.append(AdminPerson(user, ClubRole(membership.club_role), levels, set(own)))
        return out

    def levels(self, user_id: str) -> tuple[dict[str, Level], set[str]]:
        """The person's level of every right, and which of them are their own."""
        self._admin(user_id)
        own = own_levels(self.db, self.club_id, user_id)
        return {r.key: own.get(r.key, r.default) for r in ADMIN_RIGHTS}, set(own)

    def _grant(self, user_id: str, key: str) -> PermissionGrant | None:
        return self.db.scalar(
            select(PermissionGrant).where(
                PermissionGrant.club_id == self.club_id,
                PermissionGrant.user_id == user_id,
                PermissionGrant.resource == key,
            )
        )

    def set_level(self, user_id: str, key: str, level: str) -> Level:
        """The person's own level of one right. The default level is kept as a row too:
        it stays when the default changes."""
        self._admin(user_id)
        right = BY_KEY.get(key)
        if right is None:
            raise ValidationFailed({"resource": "validation.invalid_choice"})
        try:
            lvl = Level(level)
        except ValueError:
            raise ValidationFailed({"level": "validation.invalid_choice"}) from None
        if lvl not in right.levels:
            raise ValidationFailed({"level": "validation.invalid_choice"})
        grant = self._grant(user_id, key)
        if grant is None:
            grant = PermissionGrant(club_id=self.club_id, user_id=user_id, resource=key)
            self.db.add(grant)
        grant.level = lvl.value
        grant.updated_by = self.actor.user_id
        self.db.commit()
        return lvl

    def clear(self, user_id: str, key: str) -> Level:
        """Drop the person's own level: the right's default applies again."""
        self._admin(user_id)
        right = BY_KEY.get(key)
        if right is None:
            raise ValidationFailed({"resource": "validation.invalid_choice"})
        grant = self._grant(user_id, key)
        if grant is not None:
            self.db.delete(grant)
            self.db.commit()
        return right.default

    def set_admin_powers(self, user_id: str, enabled: bool) -> None:
        """Give a coach-tier person (head coach, coach, assistant) the administrator's
        powers in this club, or take them away; the powers come with the default admin
        rights. Their sessions end, so the new tier (and two-step sign-in, when it is
        required of administrators) applies at the next sign-in."""
        user, membership = self._membership(user_id)
        if user.is_superadmin or user.id == self.actor.user_id:
            raise ValidationFailed({"_": "admin.rights.error.not_coach"})
        if Role(membership.role) != Role.COACH:
            raise ValidationFailed({"_": "admin.rights.error.not_coach"})
        if bool(membership.admin_rights) == enabled:
            return
        membership.admin_rights = enabled
        if not enabled:
            drop_admin_levels(self.db, self.club_id, user_id)
            # Nothing to release: with the powers he is named as nobody's appointer
            # (``records_appointer``), so his own «Моя команда» stays (roles.md §9.1).
            # Their staff invitations stop working with the powers (athlete ones stay:
            # a coach may invite athletes).
            for inv in self.db.scalars(
                select(Invitation).where(
                    Invitation.club_id == self.club_id,
                    Invitation.created_by == user_id,
                    Invitation.role != Role.ATHLETE.value,
                    Invitation.accepted_at.is_(None),
                    Invitation.revoked_at.is_(None),
                )
            ):
                inv.revoked_at = utcnow()
        if self.settings is not None:
            AuthService(self.db, self.settings).revoke_all(user_id)
        self.db.commit()
