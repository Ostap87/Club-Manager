"""Invitations: an administrator gives a one-time link, the invited person opens it and
creates their own account (username and password of their choice).

Only the SHA-256 of the token is stored, so a link is shown exactly once; a new link can
be issued for the same invitation. A link works once and for a limited time
(``SCM_INVITE_HOURS``, 72 by default).

Modules add what else is decided at invitation time through the ``invitation.option``
extension point (the athletes module: the member clubs a coach works with). The answer is
stored with the invitation and applied when the account is created.
"""

from __future__ import annotations

import secrets
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any

from sqlalchemy import and_, or_, select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.core.admin.permissions import PermissionMatrixService
from app.core.admin.service import MANAGEABLE_ROLES, USERNAME_ALLOWED
from app.core.audit.service import bind_actor, record
from app.core.auth.email import InvalidEmail, normalize_email
from app.core.auth.passwords import hash_password, password_policy_errors
from app.core.auth.service import AuthService, hash_token, normalize_username
from app.core.auth.weak_passwords import guessable_names
from app.core.config import Settings
from app.core.context import Actor
from app.core.db import utcnow
from app.core.errors import ValidationFailed
from app.core.events.bus import DomainEvent, bus
from app.core.ids import new_id
from app.core.models import (
    PRESET_ROLES,
    STAFF_CLUB_ROLES,
    ClubRole,
    Invitation,
    Role,
    User,
    UserClub,
)
from app.core.modules.registry import ModuleAccess, registry
from app.core.rbac import presets
from app.core.rbac.appoint import (
    APPOINT,
    apply_caps,
    appointer,
    check_invite_limit,
    may_appoint,
    records_appointer,
)
from app.core.rbac.service import PermissionDenied, SuperadminRequired

INVITE_OPTION = "invitation.option"
# (session, club id, the new user) -> the page the person starts with after joining ("fill in
# your contacts"), or "". The first module with an answer wins; the page itself offers to skip.
FIRST_STEP = "invitation.first_step"
OPTION_FIELD = "opt_"  # form field prefix: opt_<key>


@dataclass(frozen=True)
class InviteOption:
    """Something decided when a person is invited and applied when they join."""

    key: str  # key in ``Invitation.options``
    template: str  # partial inside the invitation form; gets ``option`` and ``choices``
    roles: tuple[str, ...]  # roles the option is for
    choices: Callable[[Session, str], Any]  # (session, club id) -> what the form offers
    # (session, club id, submitted values) -> JSON-safe value to store
    clean: Callable[[Session, str, Sequence[str]], Any]
    # (session, club id, the new user, stored value): the account exists now
    apply: Callable[[Session, str, User, Any], None]
    # (session, club id, stored value) -> short text for the list of invitations
    describe: Callable[[Session, str, Any], str]
    # (session, the invitation) -> can it still be honoured? For an option the whole
    # invitation is about (the athlete of a personal cabinet): when the answer is no, or
    # the option's module is switched off, the link counts as cancelled and creates no
    # account. None: the option is an extra and never stops an invitation.
    usable: Callable[[Session, Invitation], bool] | None = None


@dataclass(frozen=True, kw_only=True)
class InvitationAccepted(DomainEvent):
    """An invited person created their account."""

    user_id: str
    role: str
    invited_by: str | None


class InvitationGone(Exception):
    """The link cannot be used: ``missing``, ``expired``, ``accepted`` or ``revoked``."""

    def __init__(self, state: str) -> None:
        super().__init__(state)
        self.state = state


def aware(dt: datetime) -> datetime:
    return dt if dt.tzinfo else dt.replace(tzinfo=UTC)


def state_of(inv: Invitation, now: datetime | None = None) -> str:
    if inv.accepted_at is not None:
        return "accepted"
    if inv.revoked_at is not None:
        return "revoked"
    return "expired" if aware(inv.expires_at) <= (now or utcnow()) else "pending"


class InvitationService:
    def __init__(self, db: Session, settings: Settings) -> None:
        self.db = db
        self.settings = settings

    # ---- options ----------------------------------------------------------------------

    def options(self, club_id: str, role: str | None = None) -> list[InviteOption]:
        access = ModuleAccess(self.db, club_id)
        return [
            item
            for module, item in registry.extensions(INVITE_OPTION)
            if isinstance(item, InviteOption)
            and access.is_enabled(module)
            and (role is None or role in item.roles)
        ]

    def first_step(self, user: User) -> str:
        """Where somebody who has just joined goes first; "": the home page."""
        for membership in user.memberships:
            access = ModuleAccess(self.db, membership.club_id)
            for module, step in registry.extensions(FIRST_STEP):
                if access.is_enabled(module, membership.role):
                    found = str(step(self.db, membership.club_id, user) or "")
                    if found:
                        return found
        return ""

    def honoured(self, inv: Invitation) -> bool:
        """Can the invitation still give what it promises? A staff invitation always
        can. Any other role exists only through the module that invited to it: its
        option must be there, its module switched on, and the option must agree."""
        access = ModuleAccess(self.db, inv.club_id)
        deciding = [
            (module, item)
            for module, item in registry.extensions(INVITE_OPTION)
            if isinstance(item, InviteOption) and item.usable is not None and inv.role in item.roles
        ]
        if not deciding:
            return inv.role in {r.value for r in MANAGEABLE_ROLES}
        return all(
            item.key in (inv.options or {})
            and access.is_enabled(module)
            and item.usable is not None
            and item.usable(self.db, inv)
            for module, item in deciding
        )

    def describe(self, inv: Invitation) -> list[str]:
        out = []
        for option in self.options(inv.club_id, inv.role):
            if option.key in (inv.options or {}):
                text = option.describe(self.db, inv.club_id, inv.options[option.key])
                if text:
                    out.append(text)
        return out

    # ---- administrator ----------------------------------------------------------------

    @staticmethod
    def _club(actor: Actor, authorized: bool = False) -> str:
        """The club the actor issues invitations for. An administrator may; so may a
        caller a module vouches for (``authorized``: it checked its own permission), but
        only for athlete invitations, see ``create``; and a coach appointing his own
        helpers (``appointing``, see ``create``)."""
        if actor.club_id is None or not (actor.is_admin or authorized):
            raise PermissionDenied("admin.users")
        return actor.club_id

    def _appointing_club(self, actor: Actor, role: str) -> str:
        """The club of a coach who invites a helper of ``role`` (owner's decision Q2-6):
        he must be of the coach tier, hold ``staff.appoint`` and the role must be one he
        appoints (``app.core.rbac.appoint``)."""
        if (
            actor.club_id is None
            or actor.role != Role.COACH
            or not may_appoint(self.db, actor.club_id, actor.user_id, role)
        ):
            raise PermissionDenied(APPOINT)
        return actor.club_id

    def _new_token(self, inv: Invitation) -> str:
        token = secrets.token_urlsafe(32)
        inv.token_hash = hash_token(token)
        inv.expires_at = utcnow() + timedelta(hours=self.settings.invite_hours)
        return token

    def create(
        self,
        actor: Actor,
        *,
        role: str,
        display_name: str = "",
        preset: str = "",
        option_values: Mapping[str, Sequence[str]] | None = None,
        authorized: bool = False,
        appointing: bool = False,
    ) -> tuple[Invitation, str]:
        """A new invitation and its token (the only time the token is known).

        The staff (``role``: one of ``STAFF_CLUB_ROLES``) is invited by an administrator.
        An athlete or a parent (the personal cabinet, ``role="athlete"``) is invited
        through the module that owns the cabinet: it passes ``authorized=True`` after
        checking that the actor may give access to that athlete, and this is the only
        role such a caller can invite to. ``preset`` is the old way to say which kind of
        coach (``role="coach"``, ``preset="head"``): it gives the role it stands for;
        other roles take no preset. Only the super-administrator invites an
        administrator. ``appointing``: a coach invites a helper of a role he appoints
        (``app.core.rbac.appoint``), with the role's defaults and no preset."""
        athlete = role == Role.ATHLETE.value
        if appointing:
            club_id = self._appointing_club(actor, role)
            if preset:
                raise ValidationFailed({"preset": "validation.invalid_choice"})
        else:
            club_id = self._club(actor, authorized and athlete)
        errors: dict[str, str] = {}
        club_role: ClubRole | None = None
        if preset and role != ClubRole.COACH.value:
            errors["preset"] = "validation.invalid_choice"
        if role in {r.value for r in STAFF_CLUB_ROLES}:
            club_role = ClubRole(role)
            if club_role == ClubRole.ADMIN and not actor.is_superadmin:
                raise SuperadminRequired()
            if club_role == ClubRole.COACH and preset in PRESET_ROLES:
                club_role = PRESET_ROLES[preset]
            role = club_role.tier.value
        staff = club_role is not None
        if not (staff or (athlete and authorized)):
            errors["role"] = "validation.invalid_choice"
        name = " ".join(display_name.split())
        if len(name) > 200:
            errors["display_name"] = "validation.too_long"
        chosen: str | None = None
        if role == Role.COACH.value and preset:
            if presets.get(preset) is None:
                errors["preset"] = "validation.invalid_choice"
            elif preset not in PRESET_ROLES:
                chosen = preset  # "viewer", "none": levels of the person's own
        if errors:
            raise ValidationFailed(errors)
        if appointing and actor.user_id:
            # A coach has a limited number of invitations waiting; an administrator not.
            check_invite_limit(self.db, club_id, actor.user_id)
        values = option_values or {}
        # A coach decides nothing beyond the role: the options (the member clubs an
        # invited coach works with...) are the administrator's.
        options = {
            option.key: option.clean(self.db, club_id, list(values.get(option.key, ())))
            for option in self.options(club_id, role)
            if not appointing
        }
        inv = Invitation(
            club_id=club_id,
            token_hash="",
            role=role,
            club_role=club_role.value if club_role else None,
            display_name=name or None,
            preset=chosen,
            options=options,
            created_by=actor.user_id,
            expires_at=utcnow(),
        )
        token = self._new_token(inv)
        self.db.add(inv)
        self.db.commit()
        return inv, token

    def _open(
        self,
        actor: Actor,
        invitation_id: str,
        authorized: bool = False,
        appointing: bool = False,
    ) -> Invitation:
        """An invitation of the actor's club that is still waiting (maybe expired).
        ``authorized``: see ``create``; it opens athlete invitations only.
        ``appointing``: a coach opens only the invitations he issued himself, to a role
        he still appoints."""
        inv = self.db.get(Invitation, invitation_id)
        if inv is None:
            raise LookupError(invitation_id)
        if appointing:
            if (
                inv.created_by != actor.user_id
                or inv.club_role is None
                or inv.club_id != self._appointing_club(actor, inv.club_role)
            ):
                raise LookupError(invitation_id)
        else:
            vouched = authorized and inv.role == Role.ATHLETE.value
            if inv.club_id != self._club(actor, vouched):
                raise LookupError(invitation_id)
        if state_of(inv) not in ("pending", "expired"):
            raise LookupError(invitation_id)
        return inv

    def renew(
        self,
        actor: Actor,
        invitation_id: str,
        *,
        authorized: bool = False,
        appointing: bool = False,
    ) -> tuple[Invitation, str]:
        """A fresh link for the same invitation; the old link stops working. A new link
        to the administrator role is the super-administrator's, like the invitation."""
        inv = self._open(actor, invitation_id, authorized, appointing)
        if inv.role == Role.ADMIN.value and not actor.is_superadmin:
            raise SuperadminRequired()
        if appointing and actor.user_id and state_of(inv) == "expired":
            # An expired invitation renewed waits again: it counts against the limit.
            check_invite_limit(self.db, inv.club_id, actor.user_id)
        token = self._new_token(inv)
        self.db.commit()
        return inv, token

    def revoke(
        self,
        actor: Actor,
        invitation_id: str,
        *,
        authorized: bool = False,
        appointing: bool = False,
    ) -> None:
        """Cancel the link. One to the administrator role is the super-administrator's,
        like the invitation."""
        inv = self._open(actor, invitation_id, authorized, appointing)
        if inv.role == Role.ADMIN.value and not actor.is_superadmin:
            raise SuperadminRequired()
        inv.revoked_at = utcnow()
        self.db.commit()

    def waiting_for(self, club_id: str, role: str) -> list[Invitation]:
        """Invitations to a role nobody has used yet, newest first, whoever issued them
        (for the module that owns the role's invitations)."""
        return list(
            self.db.scalars(
                select(Invitation)
                .where(
                    Invitation.club_id == club_id,
                    Invitation.role == role,
                    Invitation.accepted_at.is_(None),
                    Invitation.revoked_at.is_(None),
                )
                .order_by(Invitation.created_at.desc(), Invitation.id.desc())
            )
        )

    def waiting(self, actor: Actor) -> list[Invitation]:
        """Invitations of the staff nobody has used yet, newest first (expired ones
        included). Invitations to a personal cabinet are listed with their athlete."""
        return list(
            self.db.scalars(
                select(Invitation)
                .where(
                    Invitation.club_id == self._club(actor),
                    Invitation.role.in_([r.value for r in MANAGEABLE_ROLES]),
                    Invitation.accepted_at.is_(None),
                    Invitation.revoked_at.is_(None),
                )
                .order_by(Invitation.created_at.desc(), Invitation.id.desc())
            )
        )

    # ---- the invited person -----------------------------------------------------------

    def inviter(self, inv: Invitation) -> User | None:
        """Who issued the invitation, while they still may: an administrator; for an
        athlete invitation also a coach (the module that issued it checked the rest). A
        coach with the administrator's powers counts as an administrator."""
        if not inv.created_by:
            return None
        may_invite = or_(
            UserClub.role == Role.ADMIN.value,
            and_(UserClub.role == Role.COACH.value, UserClub.admin_rights.is_(True)),
        )
        if inv.role == Role.ATHLETE.value:
            may_invite = or_(may_invite, UserClub.role == Role.COACH.value)
        found = self.db.scalar(
            select(User)
            .join(UserClub, UserClub.user_id == User.id)
            .where(
                User.id == inv.created_by,
                User.deleted_at.is_(None),
                User.is_active.is_(True),
                UserClub.club_id == inv.club_id,
                may_invite,
            )
        )
        if (
            found is None
            and inv.role == Role.COACH.value
            and inv.club_role is not None
            and may_appoint(self.db, inv.club_id, inv.created_by, inv.club_role)
        ):
            # A coach's helper (owner's decision Q2-6), while he may still appoint one.
            found = self.db.get(User, inv.created_by)
        return found

    def waiting_appointed(self, actor: Actor) -> list[Invitation]:
        """The invitations a coach issued to his helpers that nobody used yet, newest
        first (expired ones included)."""
        if actor.club_id is None or not actor.user_id:
            return []
        return list(
            self.db.scalars(
                select(Invitation)
                .where(
                    Invitation.club_id == actor.club_id,
                    Invitation.created_by == actor.user_id,
                    Invitation.role == Role.COACH.value,
                    Invitation.accepted_at.is_(None),
                    Invitation.revoked_at.is_(None),
                )
                .order_by(Invitation.created_at.desc(), Invitation.id.desc())
            )
        )

    def lookup(self, token: str) -> tuple[Invitation | None, str]:
        """The invitation of a token and its state (``missing`` when there is none). An
        invitation is worth as much as the person behind it: once they are removed,
        switched off or no longer of a role that may invite, it counts as cancelled. So
        does one that cannot be honoured any more (see ``honoured``)."""
        if not token or len(token) > 200:
            return None, "missing"
        inv = self.db.scalar(select(Invitation).where(Invitation.token_hash == hash_token(token)))
        if inv is None:
            return None, "missing"
        state = state_of(inv)
        if state == "pending" and (self.inviter(inv) is None or not self.honoured(inv)):
            state = "revoked"
        return inv, state

    def _account_errors(self, uname: str, display_name: str, password: str) -> dict[str, str]:
        errors: dict[str, str] = {}
        if not 3 <= len(uname) <= 64 or not set(uname) <= USERNAME_ALLOWED:
            errors["username"] = "admin.users.error.username_format"
        elif self.db.scalar(select(User.id).where(User.username == uname)):
            errors["username"] = "admin.users.error.username_taken"
        if not display_name:
            errors["display_name"] = "validation.required"
        elif len(display_name) > 200:
            errors["display_name"] = "validation.too_long"
        for key in password_policy_errors(
            password,
            min_length=self.settings.password_min_length,
            username=uname,
            names=guessable_names(self.db, self.settings, None, display_name),
        ):
            errors.setdefault("password", key)
        return errors

    def accept(
        self,
        token: str,
        *,
        username: str,
        display_name: str,
        password: str,
        ip: str,
        user_agent: str = "",
        email: str | None = None,
    ) -> tuple[User, str]:
        """Create the account, apply what the administrator chose and sign the person
        in. Returns the user and the session token."""
        inv, state = self.lookup(token)
        if inv is None or state != "pending":
            raise InvitationGone(state)
        uname = normalize_username(username)
        name = " ".join(display_name.split())
        errors = self._account_errors(uname, name, password)
        try:
            address = normalize_email(email)
        except InvalidEmail:
            errors["email"] = "auth.email.invalid"
            address = None
        else:
            if address is None and inv.role == Role.ADMIN.value:
                # An administrator's account needs the minimum recovery channel.
                errors["email"] = "admin.users.error.email_required"
        if errors:
            raise ValidationFailed(errors)
        inviter = self.inviter(inv)
        if inviter is None:
            raise InvitationGone("revoked")
        # Claim the invitation first: of two requests with the same link one wins, and a
        # link renewed or expired a moment ago loses.
        now = utcnow()
        claimed = self.db.execute(
            update(Invitation)
            .where(
                Invitation.id == inv.id,
                Invitation.token_hash == hash_token(token),
                Invitation.expires_at > now,
                Invitation.accepted_at.is_(None),
                Invitation.revoked_at.is_(None),
            )
            .values(accepted_at=now)
            # In the database only: the loaded row has a naive date on SQLite.
            .execution_options(synchronize_session=False)
        )
        if claimed.rowcount != 1:  # type: ignore[attr-defined]
            self.db.rollback()
            raise InvitationGone("accepted")
        role = Role(inv.role)
        user = User(
            id=new_id(),
            username=uname,
            display_name=name,
            password_hash=hash_password(password),
            must_change_password=False,
            created_by=inv.created_by,
            email=address,
        )
        # The audit names the person who joined, from their own account row on.
        joined = Actor(user.id, name, inv.club_id, role, ip=ip)
        bind_actor(self.db, joined)
        self.db.add(user)
        try:
            self.db.flush()
        except IntegrityError as exc:  # the username was taken a moment ago
            self.db.rollback()
            raise ValidationFailed({"username": "admin.users.error.username_taken"}) from exc
        membership = UserClub(user_id=user.id, club_id=inv.club_id)
        membership.set_club_role(inv.invited_role)
        staff = inv.role in {r.value for r in MANAGEABLE_ROLES}
        # A coach acting with the administrator's powers is named as nobody's appointer.
        if staff and records_appointer(self.db, inv.club_id, inv.created_by):
            membership.appointed_by = inv.created_by
        self.db.add(membership)
        self.db.refresh(inv)
        inv.accepted_user_id = user.id
        self.db.flush()
        appointing = (
            staff
            and inviter.id == inv.created_by
            and appointer(self.db, inv.club_id, inviter.id) is not None
        )
        if appointing:
            # A coach's helper: never more than the coach has himself (Q2-6). The levels
            # are the coach's decision, and the audit says so.
            granting = Actor(inviter.id, inviter.display_name, inv.club_id, Role.COACH, ip=ip)
            bind_actor(self.db, granting)
            apply_caps(self.db, inv.club_id, inviter.id, membership)
            self.db.flush()
            bind_actor(self.db, joined)
        for option in self.options(inv.club_id, inv.role):
            if option.key in (inv.options or {}):
                option.apply(self.db, inv.club_id, user, inv.options[option.key])
        record(
            self.db,
            "invitation_accepted",
            "user",
            user.id,
            summary=f"role={inv.invited_role.value} preset={inv.preset or '-'} "
            f"invited by {inviter.display_name} ({inviter.id})",
            club_id=inv.club_id,
        )
        bus.publish(
            self.db,
            InvitationAccepted(
                club_id=inv.club_id,
                actor_id=user.id,
                user_id=user.id,
                role=role.value,
                invited_by=inv.created_by,
            ),
        )
        if (
            role == Role.COACH
            and inv.preset not in PRESET_ROLES
            and inv.preset
            and presets.get(inv.preset) is not None
        ):
            # A preset no role stands for (viewer, none): levels of the person's own.
            # The levels are the inviting administrator's decision, and the audit says
            # so (commits).
            granting = Actor(inviter.id, inviter.display_name, inv.club_id, Role.ADMIN, ip=ip)
            bind_actor(self.db, granting)
            PermissionMatrixService(self.db, granting).apply_preset(user.id, inv.preset)
            bind_actor(self.db, joined)
        self.db.commit()
        session_token = AuthService(self.db, self.settings).create_session(
            user, inv.club_id, ip, user_agent=user_agent
        )
        return user, session_token


def option_values(form: Any) -> dict[str, list[str]]:
    """``opt_<key>`` fields of a submitted form (multi-valued) as {key: [values]}."""
    out: dict[str, list[str]] = {}
    for name, value in form.multi_items():
        if name.startswith(OPTION_FIELD) and isinstance(value, str):
            out.setdefault(name[len(OPTION_FIELD) :], []).append(value)
    return out
