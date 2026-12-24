"""Admin use cases: user management and the administrators' rights. The coaches'
rights, the module switches and the change log live with their pages
(``permissions.py``, ``functions.py``, ``audit.py``)."""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from typing import Any

from sqlalchemy import Select, func, select
from sqlalchemy.orm import Session

from app.core.audit.service import record
from app.core.auth.account_lock import hold_account, let_go_on_refusal
from app.core.auth.passwords import hash_password, password_policy_errors
from app.core.auth.reset import PasswordResetService, ResetRoute, ResetSent
from app.core.auth.service import AuthService, Restored, normalize_username
from app.core.auth.sign_in_changes import EMAIL, note
from app.core.auth.weak_passwords import guessable_names
from app.core.config import Settings
from app.core.context import Actor
from app.core.db import utcnow
from app.core.errors import ValidationFailed
from app.core.models import (
    STAFF_CLUB_ROLES,
    ClubRole,
    Invitation,
    PermissionGrant,
    Role,
    User,
    UserClub,
)
from app.core.rbac.account_scope import is_protected, require_account_power
from app.core.rbac.admin_rights import (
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
    drop_admin_levels,
    drop_own_levels,
)
from app.core.rbac.permissions import Level
from app.core.rbac.service import PermissionDenied, SuperadminRequired

MANAGEABLE_ROLES = (Role.ADMIN, Role.COACH)
CHUNK = 500  # accounts read by one query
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
        """An administrator of this club, or a coach with the administrator's powers here:
        only the super-administrator changes their role (owner's decision Q8). Who may
        change the account itself: ``rbac.account_scope``."""
        return self.role == Role.ADMIN or self.admin_powers


CONFIRM_ADDRESS = "admin.users.error.confirm_email"


def address_unconfirmed(user: User, confirmed: str | None) -> bool:
    """Before a person gets the administrator's powers, the super-administrator confirms
    that the account's address is the person's own: links for a new password go there. An
    account without an address has nothing to confirm (it gets a temporary password)."""
    from app.core.auth.email import InvalidEmail, normalize_email

    try:
        return bool(user.email) and normalize_email(confirmed or "") != user.email
    except InvalidEmail:
        return True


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
        # update() gave the administrator's powers and ended the old password.
        self.renewed = False
        # set_email() changed the address, also from none: both addresses are told.
        self.address_changed = False
        # set_email() changed somebody else's address: all their sessions ended.
        self.sessions_ended = False
        # reset_password() put back an address or a chat that a new device had set.
        self.restored: Restored | None = None

    def roles(self) -> list[str]:
        """The staff roles this administrator may give: an administrator is made only by
        the super-administrator."""
        return [
            r.value for r in STAFF_CLUB_ROLES if r != ClubRole.ADMIN or self.actor.is_superadmin
        ]

    def _superadmin_only(self) -> None:
        if not self.actor.is_superadmin:
            raise SuperadminRequired()

    def visible(self, *, include_deleted: bool = False) -> Select[Any]:
        """The accounts of the club this administrator is shown (``UserRow`` columns)."""
        stmt: Select[Any] = (
            select(User, UserClub.role, UserClub.club_role, UserClub.admin_rights)
            .join(UserClub, UserClub.user_id == User.id)
            .where(UserClub.club_id == self.club_id)
        )
        if not include_deleted:
            stmt = stmt.where(User.deleted_at.is_(None))
        if not self.actor.is_superadmin:
            # The super-administrator is never shown to anyone else (owner's decision Q8).
            stmt = stmt.where(User.is_superadmin.is_(False))
        return stmt

    def list(
        self, *, include_deleted: bool = False, ids: Sequence[str] | None = None
    ) -> list[UserRow]:
        """``ids``: only these accounts, in this order (a page of the list)."""
        stmt = self.visible(include_deleted=include_deleted).order_by(User.display_name)
        if ids is None:
            parts = [stmt]
        else:
            parts = [stmt.where(User.id.in_(ids[i : i + CHUNK])) for i in range(0, len(ids), CHUNK)]
        rows = [
            UserRow(u, Role(r), ClubRole(c), bool(a))
            for part in parts
            for u, r, c, a in self.db.execute(part).all()
        ]
        if ids is not None:
            place = {user_id: n for n, user_id in enumerate(ids)}
            rows.sort(key=lambda row: place[row.user.id])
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

    def _held(self, user_id: str) -> UserRow:
        """:meth:`get` for a change of the account: held until the commit, read anew."""
        hold_account(self.db, self.get(user_id).user)
        return self.get(user_id)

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
            password,
            min_length=self.settings.password_min_length,
            username=uname,
            names=guessable_names(self.db, self.settings, None, display_name),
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

    @let_go_on_refusal
    def update(
        self,
        user_id: str,
        *,
        display_name: str,
        role: str,
        is_active: bool,
        confirmed_email: str | None = None,
    ) -> User:
        """``role``: one of ``STAFF_CLUB_ROLES``. A change between staff roles drops the
        person's own levels: the new role's defaults apply (``rbac.defaults``).
        ``confirmed_email``: see :func:`address_unconfirmed`; ``renewed`` then says that
        the person needs a new password."""
        row = self._held(user_id)
        assert row.club_role is not None
        if row.role not in MANAGEABLE_ROLES:
            # A cabinet account stays what it is: it is given and taken away where the
            # athlete is, and parent or athlete follows its links, not a choice here.
            role = row.club_role.value
            errors = self._validate(None, display_name, ClubRole.COACH.value)
        else:
            errors = self._validate(None, display_name, role)
        if row.user.is_active != is_active:
            require_account_power(self.actor, row.user)
        if row.is_admin_level:
            if role != row.club_role.value:
                self._superadmin_only()  # demoting
        elif role == ClubRole.ADMIN.value:
            self._superadmin_only()  # promoting
        # A coach with the administrator's powers who keeps the role keeps them too.
        keeps_powers = row.admin_powers and role == row.club_role.value
        stays_admin = role == Role.ADMIN.value or row.user.is_superadmin or keeps_powers
        new_admin = row.role != Role.ADMIN and not keeps_powers
        email_removed = row.user.id in self._emails_removed
        if stays_admin and not row.user.email and (new_admin or email_removed):
            # A new administrator needs an address, and an administrator's address is
            # replaced, not removed (an older administrator without one keeps the hint).
            errors["email"] = "admin.users.error.email_required"
        promoting = role == Role.ADMIN.value and not row.is_admin_level
        renewing = promoting and not is_protected(row.user)
        if renewing and address_unconfirmed(row.user, confirmed_email):
            errors.setdefault("confirmed_email", CONFIRM_ADDRESS)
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
        if renewing:
            AuthService(self.db, self.settings).renew_sign_in(row.user)
            self.renewed = True
        if promoting or not is_active:
            # New powers begin with a new sign-in, as in ``set_admin_powers``.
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

    @let_go_on_refusal
    def reset_password(self, user_id: str, password: str) -> None:
        hashed = hash_password(password)  # slow: before the account is held
        row = self._held(user_id)
        if row.user.is_superadmin and not self.actor.is_superadmin:
            raise ValidationFailed({"_": "admin.users.error.superadmin"})
        require_account_power(self.actor, row.user)
        errs = password_policy_errors(
            password,
            min_length=self.settings.password_min_length,
            username=row.user.username,
            names=guessable_names(self.db, self.settings, row.user),
        )
        if errs:
            raise ValidationFailed({"password": errs[0]})
        row.user.password_hash = hashed
        row.user.must_change_password = True
        auth = AuthService(self.db, self.settings)
        auth.revoke_all(row.user.id)
        auth.cancel_resets(row.user.id)
        # A letter «Це не я» from before must not shut the password just given, and the
        # password is not to be told to an address a new device set: that goes back.
        self.restored = auth.forget_answers(row.user)
        record(self.db, "password_reset", "user", row.user.id)
        self.db.commit()

    def reset_link_route(self, user_id: str) -> ResetRoute:
        """How a reset link would reach the person, or why it cannot (the user page)."""
        row = self.get(user_id)
        return PasswordResetService(self.db, self.settings).route_for(row.user, self.club_id)

    @let_go_on_refusal
    def send_reset_link(self, user_id: str) -> ResetSent:
        """Send the owner of the account a link to set a new password (requirement 4.3).
        The password, the sessions and two-step sign-in stay as they are until the owner
        uses it. The same people as for a temporary password, and the administrator's own
        account too: the link goes to the account's address, never to this page."""
        row = self._held(user_id)
        require_account_power(self.actor, row.user, own=True)
        assert self.actor.user_id is not None
        svc = PasswordResetService(self.db, self.settings)
        route = svc.route_for(row.user, self.club_id)
        if route.problem:
            raise ValidationFailed({"_": route.problem})
        return svc.send_for(row.user, self.actor.user_id, self.club_id)

    @let_go_on_refusal
    def set_email(self, user_id: str, raw: str | None, *, commit: bool = True) -> str | None:
        """Set the account's e-mail address. Returns the previous address when it changed
        (the caller tells it), otherwise None. A super-admin's address is changed only by
        a super-admin: the address is where a password reset link goes. An administrator's
        or a super-admin's address can be replaced, not removed. With
        ``commit=False`` the change waits for the caller's commit (the user form checks
        the address before it saves anything else)."""
        from app.core.auth.email import InvalidEmail, normalize_email

        row = self._held(user_id)
        try:
            email = normalize_email(raw)
        except InvalidEmail as e:
            raise ValidationFailed({"email": "auth.email.invalid"}) from e
        if email == row.user.email:
            return None
        if row.user.is_superadmin and not self.actor.is_superadmin:
            raise ValidationFailed({"_": "admin.users.error.superadmin"})
        require_account_power(self.actor, row.user, own=True)  # reset links go there
        if email is None and commit and (row.is_admin_level or is_protected(row.user)):
            # The address is the minimum way an administrator gets a reset link back.
            # With commit=False, update() checks it against the role after the change.
            raise ValidationFailed({"email": "admin.users.error.email_required"})
        old = row.user.email
        row.user.email = email
        self.address_changed = True
        note(self.db, row.user, EMAIL, old, email)  # their own address, changed from here
        if email is None:
            self._emails_removed.add(row.user.id)
        auth = AuthService(self.db, self.settings)
        auth.cancel_resets(row.user.id)
        if row.user.id != self.actor.user_id:
            # Whoever is signed in there may be the one the old address belonged to: every
            # session of the person ends, and so do the links «Це не я» sent before.
            auth.revoke_all(row.user.id)
            auth.end_answer_links(row.user.id)
            record(self.db, "session_revoked", "user", row.user.id)
            self.sessions_ended = True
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
        require_account_power(self.actor, row.user)
        auth = AuthService(self.db, self.settings)
        count = len(auth.sessions(row.user.id))
        auth.revoke_all(row.user.id)
        record(self.db, "session_revoked", "user", row.user.id, summary=f"all={count}")
        self.db.commit()
        return count

    @let_go_on_refusal
    def soft_delete(self, user_id: str) -> None:
        row = self._held(user_id)
        require_account_power(self.actor, row.user)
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

    @let_go_on_refusal
    def restore(self, user_id: str) -> None:
        row = self._held(user_id)
        require_account_power(self.actor, row.user)
        row.user.deleted_at = None
        row.user.is_active = True
        self.db.commit()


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

    def __init__(self, db: Session, actor: Actor) -> None:
        if not actor.is_superadmin:
            raise PermissionDenied("admin.rights", SUPERADMIN_ONLY_MESSAGE)
        assert actor.club_id is not None
        self.db = db
        self.actor = actor
        self.club_id: str = actor.club_id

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

    @let_go_on_refusal
    def set_admin_powers(
        self, settings: Settings, user_id: str, enabled: bool, confirmed_email: str | None = None
    ) -> bool:
        """Give a coach-tier person (head coach, coach, assistant) the administrator's
        powers in this club, or take them away; the powers come with the default admin
        rights. Their sessions end, so the new tier (and two-step sign-in, when it is
        required of administrators) applies at the next sign-in. True: the old password
        stopped working too, and the person needs a new one (``renew_sign_in``)."""
        hold_account(self.db, self._membership(user_id)[0])
        user, membership = self._membership(user_id)
        if user.is_superadmin or user.id == self.actor.user_id:
            raise ValidationFailed({"_": "admin.rights.error.not_coach"})
        if Role(membership.role) != Role.COACH:
            raise ValidationFailed({"_": "admin.rights.error.not_coach"})
        if bool(membership.admin_rights) == enabled:
            self.db.rollback()
            return False
        renewing = enabled and not is_protected(user)
        if renewing and address_unconfirmed(user, confirmed_email):
            raise ValidationFailed({"confirmed_email": CONFIRM_ADDRESS})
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
        auth = AuthService(self.db, settings)
        auth.revoke_all(user_id)
        auth.cancel_resets(user_id)
        if renewing:
            auth.renew_sign_in(user)
        self.db.commit()
        return renewing
