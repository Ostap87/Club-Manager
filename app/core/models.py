"""Core (non-module) tables: clubs, users, sessions, permissions, module toggles, audit log."""

from __future__ import annotations

from datetime import date, datetime
from enum import StrEnum
from typing import Any

from sqlalchemy import (
    JSON,
    BigInteger,
    Boolean,
    CheckConstraint,
    Date,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    String,
    Text,
    UniqueConstraint,
    event,
    false,
    inspect,
    text,
    true,
)
from sqlalchemy.orm import Mapped, Session, mapped_column, relationship

from app.core.db import Base, IdMixin, SoftDeleteMixin, TimestampMixin, utcnow


class Role(StrEnum):
    ADMIN = "admin"
    COACH = "coach"
    # The personal cabinet of an athlete or a parent: no permissions, only the pages
    # the modules open to this role (``ModuleSpec.athlete_paths``).
    ATHLETE = "athlete"


# The people who run the club. Lists of "users of the club" that mean colleagues
# (recipients, coaches to pick) ask for these roles, so accounts of athletes stay out.
STAFF_ROLES: tuple[str, ...] = (Role.ADMIN.value, Role.COACH.value)


class ClubRole(StrEnum):
    """The role people see and choose (``UserClub.club_role``). ``Role`` is its access
    tier (``UserClub.role``): every access check asks the tier, the role decides the
    default rights and the name shown (see ``docs/development/design/roles.md``)."""

    ADMIN = "admin"
    HEAD_COACH = "head_coach"
    COACH = "coach"
    ASSISTANT = "assistant"
    # The person at the reception: scans the visitors' codes and sees little else. Of the
    # coach tier like any staff, but leads no trainings (``LEADING_CLUB_ROLES``).
    RECEPTION = "reception"
    PARENT = "parent"
    ATHLETE = "athlete"

    @property
    def tier(self) -> Role:
        return _TIERS[self]

    @classmethod
    def plain(cls, tier: Role | str) -> ClubRole:
        """The role a membership of this tier has when nothing more is known."""
        return cls(Role(tier).value)


_TIERS: dict[ClubRole, Role] = {
    ClubRole.ADMIN: Role.ADMIN,
    ClubRole.HEAD_COACH: Role.COACH,
    ClubRole.COACH: Role.COACH,
    ClubRole.ASSISTANT: Role.COACH,
    ClubRole.RECEPTION: Role.COACH,
    ClubRole.PARENT: Role.ATHLETE,
    ClubRole.ATHLETE: Role.ATHLETE,
}

# Roles an administrator gives in the users list and the invitation dialog. The cabinet
# roles follow the account's links to athletes (``app.modules.portal``).
STAFF_CLUB_ROLES: tuple[ClubRole, ...] = (
    ClubRole.ADMIN,
    ClubRole.HEAD_COACH,
    ClubRole.COACH,
    ClubRole.ASSISTANT,
    ClubRole.RECEPTION,
)
# Roles with a column of default rights in the permission matrix (tier ``coach``).
COACH_CLUB_ROLES: tuple[ClubRole, ...] = (
    ClubRole.HEAD_COACH,
    ClubRole.COACH,
    ClubRole.ASSISTANT,
    ClubRole.RECEPTION,
)
# Who may be named as the coach of a group or of a training.
LEADING_CLUB_ROLES: tuple[str, ...] = tuple(
    r.value for r in STAFF_CLUB_ROLES if r != ClubRole.RECEPTION
)
CABINET_CLUB_ROLES: tuple[ClubRole, ...] = (ClubRole.PARENT, ClubRole.ATHLETE)
# The role an old permission preset of a coach stands for (``app.core.rbac.presets``).
PRESET_ROLES: dict[str, ClubRole] = {
    "head": ClubRole.HEAD_COACH,
    "coach": ClubRole.COACH,
    "assistant": ClubRole.ASSISTANT,
    "reception": ClubRole.RECEPTION,
}


def _tier_check() -> str:
    parts = []
    for tier in Role:
        names = ", ".join(f"'{r.value}'" for r in ClubRole if r.tier == tier)
        parts.append(f"(role = '{tier.value}' AND club_role IN ({names}))")
    return " OR ".join(parts)


CLUB_ROLE_TIER_CHECK = _tier_check()


class Club(IdMixin, TimestampMixin, Base):
    __tablename__ = "club"
    __audited__ = True
    # What it holds (the logo) is recorded in words by the code that changes it.
    __audit_exclude__ = frozenset({"settings"})

    name: Mapped[str] = mapped_column(String(200))
    slug: Mapped[str] = mapped_column(String(64), unique=True)
    # Per-club branding/settings (Phase 2). Kept as JSON to avoid schema churn.
    settings: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)


class User(IdMixin, TimestampMixin, SoftDeleteMixin, Base):
    __tablename__ = "user"
    __audited__ = True
    __audit_exclude__ = frozenset(
        {"password_hash", "totp_secret", "totp_next_secret", "totp_last_step", "last_login_at"}
    )
    # Exactly one super-administrator, the installation's owner (owner's decision,
    # 19.12.2026): a partial unique index holds at most one flagged row (core_0015).
    __table_args__ = (
        Index(
            "uq_user_single_superadmin",
            "is_superadmin",
            unique=True,
            sqlite_where=text("is_superadmin"),
            postgresql_where=text("is_superadmin"),
        ),
    )

    username: Mapped[str] = mapped_column(String(64), unique=True)
    display_name: Mapped[str] = mapped_column(String(200))
    # The account's own address: password reset and (later) the cabinet's reminders.
    # Lower-cased; not unique, a coach who is also a parent may use it on two accounts.
    email: Mapped[str | None] = mapped_column(String(254), nullable=True, index=True)
    password_hash: Mapped[str] = mapped_column(String(255))
    is_active: Mapped[bool] = mapped_column(Boolean, default=True)
    is_superadmin: Mapped[bool] = mapped_column(Boolean, default=False)
    must_change_password: Mapped[bool] = mapped_column(Boolean, default=False)
    # Fernet token (encrypted with a key derived from the app secret), never the raw secret.
    # About 140 characters. SQLite does not enforce VARCHAR lengths and widening the column
    # there would rebuild "user" (and cascade-delete its children, see core_0003), so the
    # declared length grows only on PostgreSQL.
    totp_secret: Mapped[str | None] = mapped_column(
        String(64).with_variant(String(255), "postgresql"), nullable=True
    )
    totp_enabled: Mapped[bool] = mapped_column(Boolean, default=False)
    # The key of the next phone, encrypted the same way: it takes the place of
    # ``totp_secret`` only when a code from that phone was right.
    totp_next_secret: Mapped[str | None] = mapped_column(String(255), nullable=True)
    # Last accepted TOTP time step: a code is accepted only for a later step (no replay).
    totp_last_step: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    last_login_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    created_by: Mapped[str | None] = mapped_column(String(26), nullable=True)
    updated_by: Mapped[str | None] = mapped_column(String(26), nullable=True)

    memberships: Mapped[list[UserClub]] = relationship(
        back_populates="user", cascade="all, delete-orphan", lazy="selectin"
    )

    def role_in(self, club_id: str) -> Role | None:
        """The access tier in the club (a coach with the administrator's powers: admin)."""
        for m in self.memberships:
            if m.club_id == club_id:
                return m.tier
        return None


class RecoveryCode(IdMixin, Base):
    """One-time 2FA recovery code. Only the Argon2 hash is stored."""

    __tablename__ = "user_recovery_code"

    user_id: Mapped[str] = mapped_column(
        String(26), ForeignKey("user.id", ondelete="CASCADE"), index=True
    )
    code_hash: Mapped[str] = mapped_column(String(255))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    used_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class UserClub(Base):
    """Membership of a user in a club with a role. A user may belong to several clubs."""

    __tablename__ = "user_club"
    __table_args__ = (CheckConstraint(CLUB_ROLE_TIER_CHECK, name="club_role_tier"),)
    __audited__ = True
    __audit_keep_values__ = True

    user_id: Mapped[str] = mapped_column(
        String(26), ForeignKey("user.id", ondelete="CASCADE"), primary_key=True
    )
    club_id: Mapped[str] = mapped_column(
        String(26), ForeignKey("club.id", ondelete="CASCADE"), primary_key=True
    )
    # The access tier (``Role``): what every access check asks.
    role: Mapped[str] = mapped_column(String(16))
    # The role shown and chosen (``ClubRole``), always of the tier above. Code that sets
    # only ``role`` gets the tier's plain role here on flush (see ``_reconcile_role``).
    club_role: Mapped[str] = mapped_column(String(16))
    # Rights of a coach-tier person: true — a resource without the person's own level
    # takes the role's default; false — it is "none" (accounts from before the roles
    # whose preset is not known keep exactly the rights they had).
    inherit_defaults: Mapped[bool] = mapped_column(Boolean, default=True)
    # A coach-tier person the super-administrator gave the administrator's powers in this
    # club (owner's decision Q8): their sessions here have the "admin" tier, the role shown
    # stays theirs. Always false for any other tier (``_reconcile_role``).
    admin_rights: Mapped[bool] = mapped_column(Boolean, default=False)
    # Who invited the person to the club (owner's decision Q2-6): a coach manages only
    # the helpers he appointed himself. No FK: the appointer's account may be purged.
    appointed_by: Mapped[str | None] = mapped_column(String(26), nullable=True)
    # Phase 2: link an athlete-role user to their athlete record (no FK: core must not
    # depend on module tables).
    athlete_id: Mapped[str | None] = mapped_column(String(26), nullable=True)

    user: Mapped[User] = relationship(back_populates="memberships")

    def set_club_role(self, club_role: ClubRole | str) -> None:
        """Set the role and its tier together."""
        found = ClubRole(club_role)
        self.club_role = found.value
        self.role = found.tier.value

    @property
    def tier(self) -> Role:
        """The tier a session in this club has: ``role``, or "admin" for a coach-tier
        person with the administrator's powers."""
        if self.role == Role.COACH.value and self.admin_rights:
            return Role.ADMIN
        return Role(self.role)

    @property
    def club_role_enum(self) -> ClubRole:
        if self.club_role and ClubRole(self.club_role).tier.value == self.role:
            return ClubRole(self.club_role)
        return ClubRole.plain(self.role)


@event.listens_for(UserClub, "before_insert")
@event.listens_for(UserClub, "before_update")
def _reconcile_role(_mapper: Any, _connection: Any, target: UserClub) -> None:
    """Keep the role and the tier one pair: a changed ``club_role`` sets the tier; a
    changed tier that no longer fits the role resets the role to the tier's plain one."""
    state = inspect(target)
    if target.club_role and state.attrs.club_role.history.has_changes():
        target.role = ClubRole(target.club_role).tier.value
    elif not target.club_role or ClubRole(target.club_role).tier.value != target.role:
        target.club_role = ClubRole.plain(target.role).value
    if target.role != Role.COACH.value:
        # An administrator has the powers anyway; a cabinet account never gets them.
        target.admin_rights = False


def _drop_lost_admin_levels(session: Session, _ctx: Any, _instances: Any) -> None:
    """A coach-tier person with the administrator's powers whose role leaves the coach
    tier loses the powers (``_reconcile_role``) and their own ``admin.*`` levels with
    them, so powers given later start from the defaults. Runs before the audit hook
    (``insert=True``), so each removed level is audited."""
    from app.core.rbac.defaults import drop_admin_levels  # it imports this module

    for target in list(session.dirty):
        if not isinstance(target, UserClub) or not target.admin_rights:
            continue
        state = inspect(target)
        if target.club_role and state.attrs.club_role.history.has_changes():
            tier = ClubRole(target.club_role).tier.value
        else:
            tier = target.role
        if tier != Role.COACH.value:
            target.admin_rights = False
            drop_admin_levels(session, target.club_id, target.user_id)


event.listen(Session, "before_flush", _drop_lost_admin_levels, insert=True)


class UserSession(Base):
    __tablename__ = "user_session"

    # SHA-256 of the opaque cookie token; the raw token is never stored.
    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    user_id: Mapped[str] = mapped_column(
        String(26), ForeignKey("user.id", ondelete="CASCADE"), index=True
    )
    club_id: Mapped[str] = mapped_column(String(26), ForeignKey("club.id", ondelete="CASCADE"))
    csrf_token: Mapped[str] = mapped_column(String(64))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    last_seen_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    # Set after password check when TOTP is still required (milestone 5 hook).
    pending_2fa: Mapped[bool] = mapped_column(Boolean, default=False)
    # Where the session was opened from, for the user's own "active sessions" list.
    ip: Mapped[str | None] = mapped_column(String(64), nullable=True)
    user_agent: Mapped[str | None] = mapped_column(String(300), nullable=True)
    # When the person last proved who they are in this session, by signing in or by the
    # password or a code once more (``app.core.auth.confirm``). NULL: a session from
    # before core_0023, asked at the first action that needs it.
    confirmed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    # The browser that signed in (``KnownDevice.id``; no FK: a device may be forgotten).
    device_id: Mapped[str | None] = mapped_column(String(26), nullable=True)
    # Wrong passwords and codes typed inside this session, and when the last one was.
    failed_confirms: Mapped[int] = mapped_column(Integer, default=0, server_default="0")
    failed_confirm_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )

    @property
    def public_id(self) -> str:
        """What the UI and the API show instead of the full hash."""
        return self.id[:16]


class KnownDevice(IdMixin, Base):
    """A browser this account has signed in from (see ``app.core.auth.devices``): the
    SHA-256 of a random cookie bound to the account, nothing that describes the browser
    but its kind in words ("Chrome, Windows"). ``alarm_hash`` is the SHA-256 of the
    single-use token of the link «Це не я» in the message about the first sign-in."""

    __tablename__ = "known_device"
    __table_args__ = (UniqueConstraint("user_id", "token_hash"),)

    user_id: Mapped[str] = mapped_column(
        String(26), ForeignKey("user.id", ondelete="CASCADE"), index=True
    )
    token_hash: Mapped[str] = mapped_column(String(64))
    kind: Mapped[str] = mapped_column(String(60), default="")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    last_seen_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    # Times it signed in: one that never came back is forgotten first.
    sign_ins: Mapped[int] = mapped_column(Integer, default=1)
    # The other devices show the notice while it is set and ``answered_at`` is not.
    noticed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    answered_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    alarm_hash: Mapped[str | None] = mapped_column(String(64), unique=True, nullable=True)
    alarm_expires_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    # «Це не я» was said about it by the link of a letter. With ``answered_at`` empty the
    # notice still stands: two-step sign-in goes back only by an answer in the program.
    refused_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    # It takes one of the day's places for new devices (``Settings.new_devices_per_day``).
    # Not one that passed two-step sign-in, and none after «Це не я» from a known device.
    counted: Mapped[bool] = mapped_column(Boolean, default=True, server_default=true())

    @property
    def waiting(self) -> bool:
        """A new device nobody has vouched for («Це я») yet."""
        return self.noticed_at is not None and self.answered_at is None

    @property
    def trusted(self) -> bool:
        """Remembered in silence or vouched for, and never refused."""
        return self.refused_at is None and not self.waiting


class DevicePass(IdMixin, Base):
    """A new browser that the day's limit of new devices refused, and the link that lets it
    in (``app.core.auth.device_pass``). Only SHA-256 hashes are kept: of the cookie of the
    browser and of the single-use token of the link. The rows of the last day are what the
    limit of such letters counts."""

    __tablename__ = "device_pass"

    user_id: Mapped[str] = mapped_column(
        String(26), ForeignKey("user.id", ondelete="CASCADE"), index=True
    )
    browser_hash: Mapped[str] = mapped_column(String(64), unique=True)
    link_hash: Mapped[str | None] = mapped_column(String(64), unique=True, nullable=True)
    kind: Mapped[str] = mapped_column(String(60), default="")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    sent_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    confirmed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    # Used by a sign-in, or ended by a change of the account's credentials.
    used_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class SignInChange(IdMixin, Base):
    """A change a person made to their own sign-in data and the device it was made from
    (``app.core.auth.sign_in_changes``). ``before`` / ``after``: an address, or the
    encrypted key of two-step sign-in. No FK to the device: it may be forgotten first;
    ``sign_in_changes.REFUSED`` stands there when it was refused."""

    __tablename__ = "sign_in_change"

    user_id: Mapped[str] = mapped_column(
        String(26), ForeignKey("user.id", ondelete="CASCADE"), index=True
    )
    device_id: Mapped[str | None] = mapped_column(String(26), nullable=True)
    kind: Mapped[str] = mapped_column(String(16))
    before: Mapped[str | None] = mapped_column(String(255), nullable=True)
    after: Mapped[str | None] = mapped_column(String(255), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class InstallationMark(Base):
    """A moment of the whole installation, by name: ``second_step`` is when the program
    began to ask administrators for two-step sign-in (``app.core.auth.second_step``)."""

    __tablename__ = "installation_mark"

    key: Mapped[str] = mapped_column(String(64), primary_key=True)
    at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class LoginAttempt(IdMixin, Base):
    __tablename__ = "login_attempt"
    __table_args__ = (
        Index("ix_login_attempt_username_created", "username", "created_at"),
        Index("ix_login_attempt_ip_created", "ip", "created_at"),
    )

    username: Mapped[str] = mapped_column(String(64))
    ip: Mapped[str] = mapped_column(String(64))
    success: Mapped[bool] = mapped_column(Boolean)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    # The trusted device (``KnownDevice.trusted``) whose cookie came with the try: such a
    # browser is judged by its own tries (``AuthService.is_locked``). No FK: the device
    # may be forgotten first.
    device_id: Mapped[str | None] = mapped_column(String(26), nullable=True)


class PasswordReset(IdMixin, Base):
    """A request for a password reset link (see ``app.core.auth.reset``).

    Every request leaves a row, also when no account matched (``user_id`` empty, no
    token): the rows are what the hourly limits per account and per address count. Only
    the SHA-256 of a token is stored; a token works once, for a limited time. ``ip`` is
    who the limit counts: a network address, or ``admin:<user id>`` for a link an
    administrator sent."""

    __tablename__ = "password_reset"
    __table_args__ = (
        Index("ix_password_reset_user_created", "user_id", "created_at"),
        Index("ix_password_reset_ip_created", "ip", "created_at"),
    )

    user_id: Mapped[str | None] = mapped_column(
        String(26), ForeignKey("user.id", ondelete="CASCADE"), nullable=True
    )
    token_hash: Mapped[str | None] = mapped_column(String(64), unique=True, nullable=True)
    ip: Mapped[str] = mapped_column(String(64))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    expires_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    used_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    cancelled_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class PermissionGrant(IdMixin, Base):
    """Per-user, per-club access level to a permission resource (see app.core.rbac)."""

    __tablename__ = "permission_grant"
    __table_args__ = (UniqueConstraint("club_id", "user_id", "resource"),)
    __audited__ = True
    __audit_keep_values__ = True

    club_id: Mapped[str] = mapped_column(String(26), ForeignKey("club.id", ondelete="CASCADE"))
    user_id: Mapped[str] = mapped_column(String(26), ForeignKey("user.id", ondelete="CASCADE"))
    resource: Mapped[str] = mapped_column(String(64))
    level: Mapped[str] = mapped_column(String(16))
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utcnow, onupdate=utcnow
    )
    updated_by: Mapped[str | None] = mapped_column(String(26), nullable=True)


class RoleGrant(IdMixin, Base):
    """The club's level for one role and resource, where the administrator changed the
    role's built-in default (``app.core.rbac.defaults``). No row: the built-in default."""

    __tablename__ = "role_grant"
    __table_args__ = (UniqueConstraint("club_id", "role", "resource"),)
    __audited__ = True
    __audit_keep_values__ = True

    club_id: Mapped[str] = mapped_column(String(26), ForeignKey("club.id", ondelete="CASCADE"))
    role: Mapped[str] = mapped_column(String(16))
    resource: Mapped[str] = mapped_column(String(64))
    level: Mapped[str] = mapped_column(String(16))
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utcnow, onupdate=utcnow
    )
    updated_by: Mapped[str | None] = mapped_column(String(26), nullable=True)


class ModuleSetting(IdMixin, Base):
    """Per-club module toggle. role='*' toggles the module for the whole club."""

    __tablename__ = "module_setting"
    __table_args__ = (UniqueConstraint("club_id", "module", "role"),)
    __audited__ = True
    __audit_keep_values__ = True

    club_id: Mapped[str] = mapped_column(String(26), ForeignKey("club.id", ondelete="CASCADE"))
    module: Mapped[str] = mapped_column(String(64))
    role: Mapped[str] = mapped_column(String(16), default="*")
    enabled: Mapped[bool] = mapped_column(Boolean, default=True)


class UiSetting(IdMixin, Base):
    """Visibility of one interface element (see ``app.core.ui``) for non-admin users.

    ``user_id='*'`` is the club default for everyone; a row with a user id overrides the
    default for that user. A missing row means "shown".
    """

    __tablename__ = "ui_setting"
    __table_args__ = (UniqueConstraint("club_id", "element", "user_id"),)
    __audited__ = True
    __audit_keep_values__ = True

    club_id: Mapped[str] = mapped_column(String(26), ForeignKey("club.id", ondelete="CASCADE"))
    element: Mapped[str] = mapped_column(String(120))
    user_id: Mapped[str] = mapped_column(String(26), default="*")
    visible: Mapped[bool] = mapped_column(Boolean, default=True)


class ClubOptionValue(IdMixin, Base):
    """The value a club chose for one declared option (see ``app.core.options``).

    One row per club and option key; no row means the declared default. The value is the
    typed JSON value (true / false, a number, a string). Written only through
    ``ClubOptions``, so every change is in the audit log with the value before and after.
    """

    __tablename__ = "club_option"
    __table_args__ = (UniqueConstraint("club_id", "key"),)
    __audited__ = True
    __audit_keep_values__ = True

    club_id: Mapped[str] = mapped_column(String(26), ForeignKey("club.id", ondelete="CASCADE"))
    key: Mapped[str] = mapped_column(String(64))
    value: Mapped[Any] = mapped_column(JSON)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utcnow, onupdate=utcnow
    )
    updated_by: Mapped[str | None] = mapped_column(String(26), nullable=True)


class UserPref(IdMixin, Base):
    """A small preference of one user in one club (see ``app.core.prefs``), for example
    which dashboard widgets are switched on. A choice of the person is audited; a mark the
    program keeps by itself (what was read, which tour was shown) is not
    (``set_pref(..., mark=True)``)."""

    __tablename__ = "user_pref"
    __audited__ = True
    audit_silent = False  # not a column: this change is a mark, not a choice
    __table_args__ = (UniqueConstraint("user_id", "club_id", "key"),)

    user_id: Mapped[str] = mapped_column(String(26), ForeignKey("user.id", ondelete="CASCADE"))
    club_id: Mapped[str] = mapped_column(String(26), ForeignKey("club.id", ondelete="CASCADE"))
    key: Mapped[str] = mapped_column(String(64))
    value: Mapped[Any] = mapped_column(JSON)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utcnow, onupdate=utcnow
    )


class Invitation(IdMixin, Base):
    """A one-time link with which an invited person creates their own account (see
    ``app.core.invitations``). Only the SHA-256 of the token is stored."""

    __tablename__ = "invitation"
    __audited__ = True
    __audit_exclude__ = frozenset({"token_hash"})

    club_id: Mapped[str] = mapped_column(
        String(26), ForeignKey("club.id", ondelete="CASCADE"), index=True
    )
    token_hash: Mapped[str] = mapped_column(String(64), unique=True)
    role: Mapped[str] = mapped_column(String(16))
    display_name: Mapped[str | None] = mapped_column(String(200), nullable=True)
    # The role given on acceptance (``ClubRole``) when it says more than ``role`` (its tier).
    club_role: Mapped[str | None] = mapped_column(String(16), nullable=True)
    # Before the roles: the permission preset applied to a coach on acceptance (see
    # ``app.core.rbac.presets``). Still honoured for invitations issued then.
    preset: Mapped[str | None] = mapped_column(String(32), nullable=True)
    # What modules decided at invitation time ("invitation.option"), by option key.
    options: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    created_by: Mapped[str | None] = mapped_column(String(26), nullable=True)
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    accepted_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    accepted_user_id: Mapped[str | None] = mapped_column(String(26), nullable=True)
    revoked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)

    @property
    def invited_role(self) -> ClubRole:
        """The role the invited person gets: the chosen one, else the one an old preset
        stands for, else the tier's plain role."""
        if self.club_role and ClubRole(self.club_role).tier.value == self.role:
            return ClubRole(self.club_role)
        if self.role == Role.COACH.value and self.preset in PRESET_ROLES:
            return PRESET_ROLES[self.preset]
        return ClubRole.plain(self.role)


class ChangeStatus(StrEnum):
    PENDING = "pending"
    APPROVED = "approved"
    REJECTED = "rejected"
    WITHDRAWN = "withdrawn"  # taken back by the person who asked, before a decision


class ChangeRequest(IdMixin, Base):
    """A proposed create/update awaiting approval (a coach's "propose" level, or an
    athlete's edit of their own data). An administrator decides; so may a coach who
    holds ``decide_permission``, for the records the handler lets them decide.

    ``payload`` holds the proposed JSON-safe field values, ``before`` the values at the
    time of the proposal (to detect conflicting edits). Modules interpret both through a
    registered :class:`app.core.changes.ChangeHandler`. Explicitly audited by the service.
    """

    __tablename__ = "change_request"
    __table_args__ = (
        Index("ix_change_request_club_status", "club_id", "status"),
        Index("ix_change_request_entity", "entity_type", "entity_id"),
    )

    club_id: Mapped[str] = mapped_column(String(26), ForeignKey("club.id", ondelete="CASCADE"))
    entity_type: Mapped[str] = mapped_column(String(64))
    entity_id: Mapped[str | None] = mapped_column(String(26), nullable=True)
    action: Mapped[str] = mapped_column(String(16))  # create | update
    payload: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)
    before: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)
    summary: Mapped[str | None] = mapped_column(String(300), nullable=True)
    # A permission ("athlete.contacts.update") that lets a non-admin decide the request;
    # empty: administrators only.
    decide_permission: Mapped[str | None] = mapped_column(String(96), nullable=True)
    status: Mapped[str] = mapped_column(String(16), default=ChangeStatus.PENDING.value)
    requested_by: Mapped[str | None] = mapped_column(String(26), nullable=True)
    requested_by_name: Mapped[str | None] = mapped_column(String(200), nullable=True)
    requested_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    decided_by: Mapped[str | None] = mapped_column(String(26), nullable=True)
    decided_by_name: Mapped[str | None] = mapped_column(String(200), nullable=True)
    decided_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    decision_note: Mapped[str | None] = mapped_column(Text, nullable=True)


class AuditLog(IdMixin, Base):
    """Append-only. DB triggers reject UPDATE, and DELETE of anything but an entry older
    than the shortest retention that is named in ``audit_removal`` (core_0018); only
    ``app.core.audit.retention`` writes there."""

    __tablename__ = "audit_log"
    __table_args__ = (
        Index("ix_audit_entity", "entity_type", "entity_id"),
        Index("ix_audit_club_created", "club_id", "created_at"),
    )

    club_id: Mapped[str | None] = mapped_column(String(26), nullable=True)
    actor_id: Mapped[str | None] = mapped_column(String(26), nullable=True)
    actor_name: Mapped[str | None] = mapped_column(String(200), nullable=True)
    action: Mapped[str] = mapped_column(String(32))
    entity_type: Mapped[str] = mapped_column(String(64))
    entity_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    changes: Mapped[dict[str, Any] | None] = mapped_column(JSON, nullable=True)
    summary: Mapped[str | None] = mapped_column(Text, nullable=True)
    ip: Mapped[str | None] = mapped_column(String(64), nullable=True)
    # Kept for the longer of the two terms (``app.core.audit.kinds.is_important``).
    important: Mapped[bool] = mapped_column(Boolean, default=False, server_default=false())
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class AuditRemoval(Base):
    """The entries of the change log that are being removed right now, their term being
    over: the database lets an entry go only while it is named here. Filled and emptied
    inside one transaction by ``app.core.audit.retention``; empty at any other time."""

    __tablename__ = "audit_removal"

    entry_id: Mapped[str] = mapped_column(String(26), primary_key=True)


class AuditRetentionRun(Base):
    """The day the job of ``app.core.audit.retention`` last ran for a club; ``scope`` is
    the club's id, empty for the entries of no club."""

    __tablename__ = "audit_retention_run"

    scope: Mapped[str] = mapped_column(String(26), primary_key=True)
    last_day: Mapped[date] = mapped_column(Date)


class TrashRetentionRun(Base):
    """The day the job of ``app.core.trash`` last ran for a club (``scope``: its id)."""

    __tablename__ = "trash_retention_run"

    scope: Mapped[str] = mapped_column(String(26), primary_key=True)
    last_day: Mapped[date] = mapped_column(Date)


class AccessTally(IdMixin, Base):
    """How many personal cards one account opened and how many records it took out in one
    hour (``app.core.watch``). Numbers only: neither whose cards nor what was in them.
    Rows live for ``watch.KEEP_DAYS`` days. Not audited: it is a counter, and the exports
    themselves are in the change log."""

    __tablename__ = "access_tally"
    __table_args__ = (UniqueConstraint("club_id", "user_id", "hour"),)

    club_id: Mapped[str] = mapped_column(String(26), ForeignKey("club.id", ondelete="CASCADE"))
    user_id: Mapped[str] = mapped_column(
        String(26), ForeignKey("user.id", ondelete="CASCADE"), index=True
    )
    # The beginning of the hour, UTC.
    hour: Mapped[datetime] = mapped_column(DateTime(timezone=True), index=True)
    cards: Mapped[int] = mapped_column(Integer, default=0)
    records: Mapped[int] = mapped_column(Integer, default=0)
    # When the letter about this account went out (``watch.send_letters``).
    told_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
