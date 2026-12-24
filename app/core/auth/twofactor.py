"""Two-factor authentication (TOTP + one-time recovery codes) for user accounts."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime
from typing import Any

from sqlalchemy import delete, func, select, update
from sqlalchemy.orm import Session

from app.core.audit.service import record
from app.core.auth import second_step, totp
from app.core.auth.account_lock import hold_account, hold_own_account, let_go_on_refusal
from app.core.auth.passwords import verify_password
from app.core.auth.service import Accept, AuthError, AuthService, Restored
from app.core.auth.sign_in_changes import CODES, SECOND_STEP, key_of, note
from app.core.config import Settings
from app.core.context import Actor, acting_as
from app.core.db import utcnow
from app.core.errors import NotAuthenticated
from app.core.models import RecoveryCode, User, UserSession
from app.core.rbac.account_scope import MESSAGE, may_change_account

ISSUER = "Sport Club Manager"


# How long the key of the next phone waits for its first right code.
NEXT_PHONE_MINUTES = 30


@dataclass(frozen=True)
class _Codes:
    plain: list[str]
    hashes: list[str]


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
        # Other sessions that ended when ``confirm`` switched two-step sign-in on.
        self.sessions_ended = 0
        # What ``reset`` put back: an address or a chat that a new device had set.
        self.restored: Restored | None = None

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

    def find_second_factor(self, user: User, code: str) -> Callable[[], bool] | None:
        """A current TOTP code (not used before) or an unused recovery code; None: neither.
        Slow for a recovery code, so nothing should be held meanwhile. What is returned uses
        the code up; it is called with the account held and says whether it still could."""
        if not user.totp_enabled:
            return None
        normalized = totp.normalize_code(code)
        if len(normalized) == totp.DIGITS and normalized.isdigit():
            try:
                step = totp.matching_step(
                    self._secret(user), normalized, last_step=user.totp_last_step
                )
            except TwoFactorError:
                # Secret not readable (SCM_SECRET_KEY changed): only recovery codes work.
                return None
            return None if step is None else lambda: self._use_totp(user, normalized)
        if not totp.looks_like_recovery_code(normalized):
            return None
        rows = self.db.execute(
            select(RecoveryCode.id, RecoveryCode.code_hash).where(
                RecoveryCode.user_id == user.id, RecoveryCode.used_at.is_(None)
            )
        ).all()
        for row_id, code_hash in rows:
            if totp.recovery_code_matches(code_hash, normalized):
                return lambda: self._use_recovery_code(user, row_id)
        return None

    def _use_totp(self, user: User, code: str) -> bool:
        try:
            return user.totp_enabled and self._check_totp(user, code)
        except TwoFactorError:
            return False

    def _use_recovery_code(self, user: User, row_id: str) -> bool:
        used = self.db.execute(
            update(RecoveryCode)
            .where(RecoveryCode.id == row_id, RecoveryCode.used_at.is_(None))
            .values(used_at=utcnow())
            .execution_options(synchronize_session=False)
        )
        if not user.totp_enabled or used.rowcount != 1:  # type: ignore[attr-defined]
            return False
        record(self.db, "2fa_recovery_used", "user", user.id)
        return True

    @staticmethod
    def _make_codes() -> _Codes:
        """New recovery codes and their hashes: slow, before the account is held."""
        plain = totp.new_recovery_codes()
        return _Codes(plain, [totp.hash_recovery_code(code) for code in plain])

    def _store_codes(self, user: User, codes: _Codes) -> None:
        self.db.execute(delete(RecoveryCode).where(RecoveryCode.user_id == user.id))
        self.db.add_all(RecoveryCode(user_id=user.id, code_hash=h) for h in codes.hashes)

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

    def _next_secret(self, stored: str) -> str:
        """The key of the next phone while it may still be confirmed."""
        return totp.decrypt_secret(stored, self._key(), max_age=NEXT_PHONE_MINUTES * 60)

    def waiting(self, user: User) -> SetupInfo | None:
        """The setup that waits for its first right code: of the first phone, or of the
        next one while the old one still works."""
        if not user.totp_enabled:
            return self.setup_info(user)
        if not user.totp_next_secret:
            return None
        try:
            return self._info(user, self._next_secret(user.totp_next_secret))
        except totp.SecretUnreadable:
            return None

    @let_go_on_refusal
    def confirm(
        self, user: User, code: str, ip: str = "", session: UserSession | None = None
    ) -> list[str]:
        """The first right code switches two-step sign-in on, or moves it to the next phone:
        only now the old key and the old recovery codes stop working. With two-step sign-in
        on the tries are counted (``AuthService.prove``); the first setup shows its key to
        the very person who types the code, so there is nothing to guess. Switching it on
        ends the other sessions of the account (``AuthService.end_other_sessions``): they
        began with the password alone."""
        hold_own_account(self.db, user)
        moving = user.totp_enabled
        stored = user.totp_next_secret if moving else user.totp_secret
        if not stored:
            raise TwoFactorError("auth.2fa.already_enabled" if moving else "auth.2fa.not_set_up")
        try:
            secret = (
                self._next_secret(stored) if moving else totp.decrypt_secret(stored, self._key())
            )
        except totp.SecretUnreadable as e:
            key = "auth.2fa.next_expired" if moving else "auth.2fa.secret_unreadable"
            raise TwoFactorError(key) from e
        self.db.commit()  # lets the account go: what follows is slow
        params: dict[str, Any] = {}
        codes = _Codes([], [])
        step = None

        def check() -> str | Accept:
            nonlocal codes, step
            step = totp.matching_step(secret, code, last_step=None)
            if step is None:
                ahead = totp.clock_difference(secret, code)
                if ahead is None:
                    return "auth.2fa.code_invalid"
                params["minutes"] = abs(ahead)
                return "auth.2fa.clock_behind" if ahead > 0 else "auth.2fa.clock_ahead"
            codes = self._make_codes()
            return still_waits

        def still_waits() -> str | None:
            now = user.totp_next_secret if user.totp_enabled else user.totp_secret
            if user.totp_enabled == moving and now == stored:
                return None
            return "auth.2fa.already_enabled" if user.totp_enabled else "auth.2fa.not_set_up"

        problem: str | None
        if moving:
            problem = AuthService(self.db, self.settings).prove(user, check, ip, session)
        else:
            found = check()
            if isinstance(found, str):
                problem = found
            else:
                hold_own_account(self.db, user)
                problem = found()
        if problem is not None:
            raise TwoFactorError(problem, **(params if "clock" in problem else {}))
        before = key_of(user)
        user.totp_secret = stored
        user.totp_next_secret = None
        user.totp_enabled = True
        user.totp_last_step = step
        self._store_codes(user, codes)
        note(self.db, user, SECOND_STEP, before, stored)
        record(self.db, "2fa_replaced" if before else "2fa_enabled", "user", user.id)
        if not moving:
            auth = AuthService(self.db, self.settings)
            self.sessions_ended = auth.end_other_sessions(user, session)
        self.db.commit()
        return codes.plain

    @let_go_on_refusal
    def regenerate_codes(
        self, user: User, code: str, ip: str = "", session: UserSession | None = None
    ) -> list[str]:
        auth = AuthService(self.db, self.settings)
        if not user.totp_enabled:
            raise TwoFactorError("auth.2fa.not_enabled")

        codes = _Codes([], [])

        def check() -> str | Accept:
            nonlocal codes
            step = totp.matching_step(self._secret(user), code, last_step=user.totp_last_step)
            if step is None:
                return "auth.2fa.code_invalid"
            codes = self._make_codes()
            return lambda: None if self._use_totp(user, code) else "auth.2fa.code_invalid"

        if problem := auth.prove(user, check, ip, session):
            raise TwoFactorError(problem)
        self._store_codes(user, codes)
        note(self.db, user, CODES)
        record(self.db, "2fa_recovery_regenerated", "user", user.id)
        self.db.commit()
        return codes.plain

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

        def check() -> str | Accept:
            if not user.totp_enabled:
                raise TwoFactorError("auth.2fa.not_enabled")
            if not verify_password(user.password_hash, password):
                return "auth.password.current_wrong"
            use = self.find_second_factor(user, code)
            if use is None:
                return "auth.2fa.code_invalid"
            return lambda: None if use() else "auth.2fa.code_invalid"

        if problem := auth.prove(user, check, ip, session):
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

    def complete_login(
        self, pending: UserSession, user: User, code: str, ip: str, device: str | None = None
    ) -> str:
        """Second login step. On success the pending session is replaced by a new one
        (new id and cookie), so a token seen before the second step is worthless.
        ``device``: the known device of the browser (``AuthService.trusted_device``), by
        whose own wrong tries it is judged."""
        self._hold_pending(pending, user)
        auth = AuthService(self.db, self.settings)
        if auth.is_locked(user.username, ip, device):
            refusal = auth.locked(user.username, ip, device)
            with acting_as(Actor(user.id, user.display_name, None, None, ip=ip)):
                record(self.db, "login_locked", "user", user.id)
            self.db.commit()
            raise refusal
        # Counted first, checked with nothing held, accepted with the account held again:
        # the order of ``AuthService.prove``.
        tried = auth.begin_try(user, ip, device=device)
        use = self.find_second_factor(user, code)
        ok = False
        if use is not None:
            self._hold_pending(pending, user)
            with acting_as(Actor(user.id, user.display_name, pending.club_id, None, ip=ip)):
                ok = use()
        if not ok:
            auth.record_failure(user, ip, "2fa_failed")
            raise AuthError("auth.2fa.code_invalid")
        auth.take_back(tried)
        club_id, agent = pending.club_id, pending.user_agent or ""
        auth.drop_session(pending.id)
        return auth.create_session(
            user, club_id, ip, pending=False, user_agent=agent, device=device
        )

    def finish_forced_setup(
        self, pending: UserSession, user: User, ip: str, device: str | None = None
    ) -> str:
        """After an admin set up 2FA from a pending session: issue a full session."""
        self._hold_pending(pending, user)
        auth = AuthService(self.db, self.settings)
        club_id, agent = pending.club_id, pending.user_agent or ""
        auth.drop_session(pending.id)
        return auth.create_session(
            user, club_id, ip, pending=False, user_agent=agent, device=device
        )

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
        self.restored = AuthService(self.db, self.settings).forget_answers(target)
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
        self.restored = auth.forget_answers(target)
        auth.clear_lockout(target.username)
        club_id = target.memberships[0].club_id if target.memberships else None
        record(self.db, "2fa_reset", "user", target.id, summary="cli", club_id=club_id)
        self.db.commit()
