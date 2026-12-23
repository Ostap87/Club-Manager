"""Two-factor authentication (TOTP + one-time recovery codes) for user accounts."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from typing import Any

from sqlalchemy import delete, func, select
from sqlalchemy.orm import Session

from app.core.audit.service import record
from app.core.auth import second_step, totp
from app.core.auth.account_lock import hold_account, hold_own_account, let_go, let_go_on_refusal
from app.core.auth.passwords import verify_password
from app.core.auth.service import AuthError, AuthService
from app.core.auth.sign_in_changes import CODES, SECOND_STEP, key_of, note
from app.core.config import Settings
from app.core.context import Actor, acting_as
from app.core.db import utcnow
from app.core.errors import NotAuthenticated
from app.core.models import RecoveryCode, User, UserSession
from app.core.rbac.account_scope import MESSAGE, may_change_account

ISSUER = "Sport Club Manager"


class TwoFactorError(Exception):
    def __init__(self, key: str, **params: Any) -> None:
        super().__init__(key)
        self.key = key
        self.params = params


@dataclass(frozen=True)
class SetupInfo:
    secret: str
    uri: str
    qr_svg: str
    manual_key: str


@dataclass(frozen=True)
class Status:
    enabled: bool
    recovery_codes_left: int
    required: bool
    # When nothing else opens without it; None: it is on, not required, or due already.
    due_at: datetime | None = None


class TwoFactorService:
    def __init__(self, db: Session, settings: Settings) -> None:
        self.db = db
        self.settings = settings

    # ---- helpers ----------------------------------------------------------------------
    def _key(self) -> str:
        return self.settings.resolved_secret_key()

    def _secret(self, user: User) -> str:
        if not user.totp_secret:
            raise TwoFactorError("auth.2fa.not_set_up")
        try:
            return totp.decrypt_secret(user.totp_secret, self._key())
        except totp.SecretUnreadable as e:
            raise TwoFactorError("auth.2fa.secret_unreadable") from e

    def recovery_codes_left(self, user: User) -> int:
        return int(
            self.db.scalar(
                select(func.count())
                .select_from(RecoveryCode)
                .where(RecoveryCode.user_id == user.id, RecoveryCode.used_at.is_(None))
            )
            or 0
        )

    def status(self, user: User, club_id: str) -> Status:
        duty = second_step.duty(self.db, self.settings, user, club_id)
        return Status(
            enabled=user.totp_enabled,
            recovery_codes_left=self.recovery_codes_left(user) if user.totp_enabled else 0,
            required=duty.required,
            due_at=None if user.totp_enabled or duty.overdue else duty.due_at,
        )

    def _check_totp(self, user: User, code: str) -> bool:
        step = totp.matching_step(self._secret(user), code, last_step=user.totp_last_step)
        if step is None:
            return False
        user.totp_last_step = step
        return True

    def _use_recovery_code(self, user: User, code: str) -> bool:
        rows = self.db.scalars(
            select(RecoveryCode).where(
                RecoveryCode.user_id == user.id, RecoveryCode.used_at.is_(None)
            )
        ).all()
        for row in rows:
            if totp.recovery_code_matches(row.code_hash, code):
                row.used_at = utcnow()
                record(self.db, "2fa_recovery_used", "user", user.id)
                return True
        return False

    def check_second_factor(self, user: User, code: str) -> bool:
        """A current TOTP code (not used before) or an unused recovery code."""
        if not user.totp_enabled:
            return False
        normalized = totp.normalize_code(code)
        if len(normalized) == totp.DIGITS and normalized.isdigit():
            try:
                return self._check_totp(user, normalized)
            except TwoFactorError:
                # Secret not readable (SCM_SECRET_KEY changed): only recovery codes work.
                return False
        return self._use_recovery_code(user, normalized)

    def _new_recovery_codes(self, user: User) -> list[str]:
        self.db.execute(delete(RecoveryCode).where(RecoveryCode.user_id == user.id))
        codes = totp.new_recovery_codes()
        for code in codes:
            self.db.add(RecoveryCode(user_id=user.id, code_hash=totp.hash_recovery_code(code)))
        return codes

    # ---- own account ------------------------------------------------------------------
    def setup_info(self, user: User, *, fresh: bool = False) -> SetupInfo:
        """Start (or continue) setup: a new secret is kept, unconfirmed, until confirm()."""
        if user.totp_enabled:
            raise TwoFactorError("auth.2fa.already_enabled")
        secret: str | None = None
        if user.totp_secret and not fresh:
            try:
                secret = totp.decrypt_secret(user.totp_secret, self._key())
            except totp.SecretUnreadable:
                secret = None
        if secret is None:
            hold_own_account(self.db, user)
            if user.totp_enabled:
                self.db.rollback()
                raise TwoFactorError("auth.2fa.already_enabled")
            secret = totp.new_secret()
            user.totp_secret = totp.encrypt_secret(secret, self._key())
            user.totp_last_step = None
            self.db.commit()
        return self._info(user, secret)

    def _info(self, user: User, secret: str) -> SetupInfo:
        uri = totp.provisioning_uri(secret, user.username, ISSUER)
        return SetupInfo(secret, uri, totp.qr_svg(uri), totp.manual_key(secret))

    def waiting(self, user: User) -> SetupInfo | None:
        """The setup that waits for its first right code: of the first phone, or of the
        next one while the old one still works."""
        if not user.totp_enabled:
            return self.setup_info(user)
        if not user.totp_next_secret:
            return None
        try:
            return self._info(user, totp.decrypt_secret(user.totp_next_secret, self._key()))
        except totp.SecretUnreadable:
            return None

    @let_go_on_refusal
    def confirm(self, user: User, code: str) -> list[str]:
        """The first right code switches two-step sign-in on, or moves it to the next phone:
        only now the old key and the old recovery codes stop working."""
        hold_own_account(self.db, user)
        before = key_of(user)
        stored = user.totp_next_secret if user.totp_enabled else user.totp_secret
        if user.totp_enabled and not stored:
            raise TwoFactorError("auth.2fa.already_enabled")
        if not stored:
            raise TwoFactorError("auth.2fa.not_set_up")
        try:
            secret = totp.decrypt_secret(stored, self._key())
        except totp.SecretUnreadable as e:
            raise TwoFactorError("auth.2fa.secret_unreadable") from e
        step = totp.matching_step(secret, code, last_step=None)
        if step is None:
            ahead = totp.clock_difference(secret, code)
            if ahead is None:
                raise TwoFactorError("auth.2fa.code_invalid")
            key = "auth.2fa.clock_behind" if ahead > 0 else "auth.2fa.clock_ahead"
            raise TwoFactorError(key, minutes=abs(ahead))
        user.totp_secret = stored
        user.totp_next_secret = None
        user.totp_enabled = True
        user.totp_last_step = step
        codes = self._new_recovery_codes(user)
        note(self.db, user, SECOND_STEP, before, stored)
        record(self.db, "2fa_replaced" if before else "2fa_enabled", "user", user.id)
        self.db.commit()
        return codes

    def regenerate_codes(
        self, user: User, code: str, ip: str = "", session: UserSession | None = None
    ) -> list[str]:
        auth = AuthService(self.db, self.settings)
        if not user.totp_enabled:
            raise TwoFactorError("auth.2fa.not_enabled")
        if auth.too_many_tries(user, ip, session):
            raise TwoFactorError("auth.login.locked")
        if not self._check_totp(user, code):
            self.db.commit()
            if ip:
                auth.record_failure(user, ip, "confirm_failed", session)
            raise TwoFactorError("auth.2fa.code_invalid")
        codes = self._new_recovery_codes(user)
        note(self.db, user, CODES)
        record(self.db, "2fa_recovery_regenerated", "user", user.id)
        self.db.commit()
        return codes

    def disable(
        self, user: User, password: str, code: str, ip: str, session: UserSession | None = None
    ) -> None:
        self._prove(user, password, code, ip, session)
        note(self.db, user, SECOND_STEP, key_of(user), None)
        self._clear(user)
        record(self.db, "2fa_disabled", "user", user.id)
        self.db.commit()

    def replace(
        self, user: User, password: str, code: str, ip: str, session: UserSession | None = None
    ) -> SetupInfo:
        """Another phone: its key waits beside the old one until ``confirm`` gets a right
        code from it. Whoever stops half-way goes on with the old phone."""
        self._prove(user, password, code, ip, session)
        secret = totp.new_secret()
        user.totp_next_secret = totp.encrypt_secret(secret, self._key())
        if session is not None:  # the password and a code: who it is has just been shown
            session.confirmed_at = utcnow()
        self.db.commit()
        return self._info(user, secret)

    def _prove(
        self, user: User, password: str, code: str, ip: str, session: UserSession | None
    ) -> None:
        """The password and a code (or a recovery code), counted like a sign-in. Leaves
        the account held."""
        auth = AuthService(self.db, self.settings)
        if auth.too_many_tries(user, ip, session):
            raise TwoFactorError("auth.login.locked")
        hold_own_account(self.db, user)
        problem = None
        if not user.totp_enabled:
            let_go(self.db)
            raise TwoFactorError("auth.2fa.not_enabled")
        if not verify_password(user.password_hash, password):
            problem = "auth.password.current_wrong"
        elif not self.check_second_factor(user, code):
            problem = "auth.2fa.code_invalid"
        if problem:
            let_go(self.db)
            auth.record_failure(user, ip, "confirm_failed", session)
            raise TwoFactorError(problem)

    def _clear(self, user: User) -> None:
        user.totp_enabled = False
        user.totp_secret = None
        user.totp_next_secret = None
        user.totp_last_step = None
        self.db.execute(delete(RecoveryCode).where(RecoveryCode.user_id == user.id))

    # ---- login ------------------------------------------------------------------------
    def _hold_pending(self, pending: UserSession, user: User) -> None:
        """The account is held before its sessions, like everywhere. The sign-in goes on
        only while its first step is still there and the account is open."""
        hold_own_account(self.db, user)
        there = self.db.scalar(select(UserSession.id).where(UserSession.id == pending.id))
        if there is None or not user.is_active or user.deleted_at is not None:
            self.db.rollback()
            raise NotAuthenticated()

    def complete_login(self, pending: UserSession, user: User, code: str, ip: str) -> str:
        """Second login step. On success the pending session is replaced by a new one
        (new id and cookie), so a token seen before the second step is worthless."""
        self._hold_pending(pending, user)
        auth = AuthService(self.db, self.settings)
        if auth.is_locked(user.username, ip):
            with acting_as(Actor(user.id, user.display_name, None, None, ip=ip)):
                record(self.db, "login_locked", "user", user.id)
            self.db.commit()
            raise AuthError("auth.login.locked")
        with acting_as(Actor(user.id, user.display_name, pending.club_id, None, ip=ip)):
            ok = self.check_second_factor(user, code)
        if not ok:
            self.db.commit()  # keeps a consumed TOTP step, if any
            auth.record_failure(user, ip, "2fa_failed")
            raise AuthError("auth.2fa.code_invalid")
        club_id, agent = pending.club_id, pending.user_agent or ""
        auth.drop_session(pending.id)
        return auth.create_session(user, club_id, ip, pending=False, user_agent=agent)

    def finish_forced_setup(self, pending: UserSession, user: User, ip: str) -> str:
        """After an admin set up 2FA from a pending session: issue a full session."""
        self._hold_pending(pending, user)
        auth = AuthService(self.db, self.settings)
        club_id, agent = pending.club_id, pending.user_agent or ""
        auth.drop_session(pending.id)
        return auth.create_session(user, club_id, ip, pending=False, user_agent=agent)

    # ---- administration ---------------------------------------------------------------
    def can_reset(self, actor: Actor, target: User) -> bool:
        """Super-admin: anyone. Club admin: members of their own club whose account is not
        protected (``rbac.account_scope``); their own is turned off with the password and a
        code, never here."""
        if actor.is_superadmin:
            return True
        if not actor.is_admin or actor.club_id is None:
            return False
        return target.role_in(actor.club_id) is not None and may_change_account(actor, target)

    @let_go_on_refusal
    def reset(self, actor: Actor, target: User) -> None:
        hold_account(self.db, target)
        if not self.can_reset(actor, target):
            member = actor.club_id is not None and target.role_in(actor.club_id) is not None
            raise TwoFactorError(MESSAGE if member else "error.forbidden")
        self._clear(target)
        record(self.db, "2fa_reset", "user", target.id)
        self.db.commit()

    def reset_by_cli(self, target: User) -> None:
        """The way back for whoever lost the phone and the recovery codes, also for the
        only administrator: runs on the computer itself (``app.cli reset-2fa``). The lost
        phone may still be signed in, so every session ends; a lockout after wrong codes
        ends too."""
        hold_account(self.db, target)
        self._clear(target)
        auth = AuthService(self.db, self.settings)
        auth.revoke_all(target.id)
        auth.clear_lockout(target.username)
        club_id = target.memberships[0].club_id if target.memberships else None
        record(self.db, "2fa_reset", "user", target.id, summary="cli", club_id=club_id)
        self.db.commit()
