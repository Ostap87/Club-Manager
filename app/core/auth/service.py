"""Authentication: credential checks, login throttling, server-side sessions."""

from __future__ import annotations

import hashlib
import hmac
import secrets
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta

from sqlalchemy import case, delete, func, select, update
from sqlalchemy.orm import Session

from app.core.audit.service import record
from app.core.auth import second_step
from app.core.auth.account_lock import hold_own_account, let_go
from app.core.auth.passwords import (
    hash_password,
    needs_rehash,
    password_policy_errors,
    verify_password,
)
from app.core.auth.reset_channels import forget_channels
from app.core.auth.weak_passwords import guessable_names
from app.core.config import Settings
from app.core.context import Actor, acting_as
from app.core.db import begin_write, lately, utcnow
from app.core.models import ClubRole, LoginAttempt, PasswordReset, Role, User, UserSession

# A session waiting for the TOTP code expires after this many minutes.
PENDING_MINUTES = 5
# A session of a person who must set two-step sign-in up first (``second_step``): long
# enough to install the app on the phone.
SETUP_PENDING_MINUTES = 30


class AuthError(Exception):
    def __init__(self, key: str) -> None:
        super().__init__(key)
        self.key = key


def _aware(dt: datetime) -> datetime:
    return dt if dt.tzinfo else dt.replace(tzinfo=UTC)


def hash_token(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


def normalize_username(username: str) -> str:
    return username.strip().lower()


@dataclass
class ResolvedSession:
    session: UserSession
    user: User
    role: Role
    athlete_id: str | None
    club_role: ClubRole | None = None


_BROWSERS = (  # first match wins: Edge and Opera also say "Chrome", Chrome says "Safari"
    ("Edg", "Edge"),
    ("OPR", "Opera"),
    ("Firefox", "Firefox"),
    ("Chrome", "Chrome"),
    ("Safari", "Safari"),
)
_SYSTEMS = (
    ("iPhone", "iPhone"),
    ("iPad", "iPad"),
    ("Android", "Android"),
    ("Windows", "Windows"),
    ("Mac OS X", "macOS"),
    ("Linux", "Linux"),
)


def describe_user_agent(user_agent: str | None) -> str:
    """ "Chrome, Windows" from a User-Agent header; empty when nothing is recognised."""
    ua = user_agent or ""
    browser = next((name for mark, name in _BROWSERS if mark in ua), "")
    system = next((name for mark, name in _SYSTEMS if mark in ua), "")
    return ", ".join(x for x in (browser, system) if x)


class AuthService:
    def __init__(self, db: Session, settings: Settings) -> None:
        self.db = db
        self.settings = settings

    # ---- throttling -------------------------------------------------------------------
    def _recent_failures(self, *, username: str | None = None, ip: str | None = None) -> int:
        window = timedelta(minutes=self.settings.login_lockout_minutes)
        stmt = (
            select(func.count())
            .select_from(LoginAttempt)
            .where(
                lately(LoginAttempt.created_at, window, utcnow()), LoginAttempt.success.is_(False)
            )
        )
        if username is not None:
            stmt = stmt.where(LoginAttempt.username == username)
        if ip is not None:
            stmt = stmt.where(LoginAttempt.ip == ip)
        return int(self.db.scalar(stmt) or 0)

    def is_locked(self, username: str, ip: str) -> bool:
        limit = self.settings.login_max_attempts
        return (
            self._recent_failures(username=username) >= limit
            or self._recent_failures(ip=ip) >= limit * 4
        )

    # ---- login ------------------------------------------------------------------------
    def authenticate(self, username: str, password: str, ip: str) -> User:
        uname = normalize_username(username)[:64]
        # The try is counted before the password is looked at, so many at the same moment
        # get no more of them than the limit. The account is not held meanwhile: checking
        # a password takes long, and anybody can ask.
        begin_write(self.db)
        user = self.db.scalar(
            select(User).where(User.username == uname, User.deleted_at.is_(None)).with_for_update()
        )
        if self.is_locked(uname, ip):
            with acting_as(Actor(None, None, None, None, ip=ip)):
                record(self.db, "login_locked", "user", None, summary=uname)
            self.db.commit()
            raise AuthError("auth.login.locked")
        attempt = LoginAttempt(username=uname, ip=ip, success=False)
        self.db.add(attempt)
        self.db.commit()

        ok = verify_password(user.password_hash if user else None, password)
        if user is None or not ok or not user.is_active or not user.memberships:
            with acting_as(Actor(None, None, None, None, ip=ip)):
                record(self.db, "login_failed", "user", user.id if user else None)
            self.db.commit()
            raise AuthError("auth.login.invalid")

        hold_own_account(self.db, user)
        if not user.is_active or user.deleted_at is not None:
            self.db.rollback()
            raise AuthError("auth.login.invalid")
        if needs_rehash(user.password_hash):
            user.password_hash = hash_password(password)
        attempt.success = True
        return user

    def second_step_required(self, user: User, club_id: str) -> bool:
        """After the password: a code is due (2FA on), or setting it up is (``second_step``)."""
        return user.totp_enabled or self.setup_required(user, club_id)

    def must_use_2fa(self, user: User, club_id: str) -> bool:
        """Two-step sign-in is obligatory for this account in the club, also while the
        days to set it up still run (``app.core.auth.second_step``)."""
        return second_step.duty(self.db, self.settings, user, club_id).required

    def setup_required(self, user: User, club_id: str) -> bool:
        return (
            not user.totp_enabled
            and second_step.duty(self.db, self.settings, user, club_id).overdue
        )

    def create_session(
        self,
        user: User,
        club_id: str,
        ip: str,
        *,
        pending: bool | None = None,
        user_agent: str = "",
    ) -> str:
        """Create a session. A pending session (``pending_2fa``) counts as anonymous
        everywhere except the second login step / forced 2FA setup and expires soon."""
        hold_own_account(self.db, user)
        if pending is None:
            pending = self.second_step_required(user, club_id)
        token = secrets.token_urlsafe(32)
        now = utcnow()
        if pending:
            minutes = PENDING_MINUTES if user.totp_enabled else SETUP_PENDING_MINUTES
            expires = now + timedelta(minutes=minutes)
        else:
            expires = now + timedelta(hours=self.settings.session_ttl_hours)
        self.db.add(
            UserSession(
                id=hash_token(token),
                user_id=user.id,
                club_id=club_id,
                csrf_token=secrets.token_urlsafe(32),
                created_at=now,
                expires_at=expires,
                last_seen_at=now,
                pending_2fa=pending,
                # Whoever has just signed in has just shown who they are (``confirm``).
                confirmed_at=None if pending else now,
                ip=ip[:64] or None,
                user_agent=user_agent[:300] or None,
            )
        )
        role = user.role_in(club_id)
        with acting_as(Actor(user.id, user.display_name, club_id, role, ip=ip)):
            if pending:
                record(self.db, "login_2fa_pending", "user", user.id)
            else:
                user.last_login_at = now
                record(self.db, "login", "user", user.id)
        # Opportunistic cleanup of expired sessions.
        self.db.execute(
            delete(UserSession)
            .where(UserSession.expires_at < now)
            .execution_options(synchronize_session=False)
        )
        self.db.commit()
        return token

    def resolve(self, token: str | None) -> ResolvedSession | None:
        if not token:
            return None
        sess = self.db.get(UserSession, hash_token(token))
        if sess is None:
            return None
        now = utcnow()
        if _aware(sess.expires_at) < now:
            self.db.delete(sess)
            self.db.commit()
            return None
        user = self.db.get(User, sess.user_id)
        if user is None or not user.is_active or user.deleted_at is not None:
            return None
        # The super-administrator has full rights in every club, by his flag: a lower row
        # of his (coach, athlete, parent) never confines him, and in a club where he has
        # no row (``app.core.auth.club_switch``) none is written. Losing the flag ends a
        # session in a club without his row.
        if user.is_superadmin:
            self._slide(sess, now)
            return ResolvedSession(sess, user, Role.ADMIN, None, ClubRole.ADMIN)
        membership = next((m for m in user.memberships if m.club_id == sess.club_id), None)
        if membership is None:
            return None
        self._slide(sess, now)
        return ResolvedSession(
            sess, user, membership.tier, membership.athlete_id, membership.club_role_enum
        )

    def _slide(self, sess: UserSession, now: datetime) -> None:
        # Sliding expiration, throttled to one write per minute. Pending sessions never slide.
        if not sess.pending_2fa and (now - _aware(sess.last_seen_at)).total_seconds() > 60:
            sess.last_seen_at = now
            sess.expires_at = now + timedelta(hours=self.settings.session_ttl_hours)
            self.db.commit()

    def record_failure(
        self, user: User, ip: str, action: str, session: UserSession | None = None
    ) -> None:
        """Count a failed second-factor attempt like a failed password (shared lockout);
        ``session``: it was typed inside this one, which counts its own too."""
        if session is not None:
            window = timedelta(minutes=self.settings.login_lockout_minutes)
            fresh = lately(UserSession.failed_confirm_at, window, utcnow())
            self.db.execute(
                update(UserSession)
                .where(UserSession.id == session.id)
                .values(
                    failed_confirms=case((fresh, UserSession.failed_confirms + 1), else_=1),
                    failed_confirm_at=utcnow(),
                )
                .execution_options(synchronize_session=False)
            )
        self.db.add(LoginAttempt(username=user.username, ip=ip, success=False))
        with acting_as(Actor(user.id, user.display_name, None, None, ip=ip)):
            record(self.db, action, "user", user.id)
        self.db.commit()

    def too_many_tries(self, user: User, ip: str, session: UserSession | None = None) -> bool:
        """The limit for a password or a code asked outside the sign-in form. An open
        session is judged by its own wrong tries, wherever it goes: whoever tries
        passwords from the same address (behind a proxy everybody may have one) does not
        keep the owner from confirming. It gives nobody more tries, as a new session
        needs the whole sign-in with its own limits. Without a session: the wrong ones of
        this login from this address."""
        limit = self.settings.login_max_attempts
        if session is None:
            return bool(ip) and self._recent_failures(username=user.username, ip=ip) >= limit
        window, now = timedelta(minutes=self.settings.login_lockout_minutes), utcnow()
        row = self.db.execute(
            select(UserSession.failed_confirms, UserSession.failed_confirm_at).where(
                UserSession.id == session.id
            )
        ).first()
        if row is None or row[1] is None:
            return False
        # As ``lately``: a try written by a clock that was far ahead does not hold.
        return bool(row[0] >= limit and now - window <= _aware(row[1]) <= now + window)

    def prove(
        self,
        user: User,
        check: Callable[[], str | None],
        ip: str,
        session: UserSession | None,
    ) -> str | None:
        """The one place where a password or a code is asked outside the sign-in form.
        ``check`` returns the i18n key of what is wrong and then has changed nothing; None:
        it is right. The account is held from the count of the wrong tries until the new
        one is written, so requests sent at the same moment get no more tries than the
        limit. Returns the refusal with the account let go, or None: it stays held until
        the commit."""
        hold_own_account(self.db, user)
        if self.too_many_tries(user, ip, session):
            let_go(self.db)
            return "auth.login.locked"
        problem = check()
        if problem is None:
            return None
        if ip or session is not None:
            self.record_failure(user, ip, "confirm_failed", session)  # commits
        let_go(self.db)
        return problem

    def ask_password(
        self, user: User, password: str, ip: str, session: UserSession | None
    ) -> str | None:
        """The current password before a change of the account's own sign-in data
        (``prove``)."""

        def check() -> str | None:
            right = verify_password(user.password_hash, password)
            return None if right else "auth.password.current_wrong"

        return self.prove(user, check, ip, session)

    def drop_session(self, session_id: str) -> None:
        self.db.execute(delete(UserSession).where(UserSession.id == session_id))

    def logout(self, token: str | None) -> None:
        if not token:
            return
        sess = self.db.get(UserSession, hash_token(token))
        if sess is not None:
            record(self.db, "logout", "user", sess.user_id)
            self.db.delete(sess)
            self.db.commit()

    def revoke_all(self, user_id: str, *, except_session: str | None = None) -> None:
        stmt = delete(UserSession).where(UserSession.user_id == user_id)
        if except_session:
            stmt = stmt.where(UserSession.id != except_session)
        self.db.execute(stmt)

    def cancel_resets(self, user_id: str) -> None:
        """Password reset links of the account that still wait stop working. Called on
        every change of a credential (password, address, a temporary password, the
        account deactivated or deleted), so a link asked for before cannot undo it."""
        self.db.execute(
            update(PasswordReset)
            .where(
                PasswordReset.user_id == user_id,
                PasswordReset.token_hash.is_not(None),
                PasswordReset.used_at.is_(None),
                PasswordReset.cancelled_at.is_(None),
            )
            .values(cancelled_at=utcnow())
            .execution_options(synchronize_session=False)
        )

    def renew_sign_in(self, user: User) -> None:
        """The account gets the administrator's powers and starts anew: the old password,
        sessions, reset links and linked channels stop working. The person sets a new
        password by a link to the confirmed address, or gets a temporary one. Two-step
        sign-in stays when it is on; a setup that was not finished starts again. The
        caller holds the account. Not committed."""
        user.password_hash = hash_password(secrets.token_urlsafe(32))
        user.must_change_password = True
        user.totp_next_secret = None
        if not user.totp_enabled:
            user.totp_secret = None
            user.totp_last_step = None
        self.revoke_all(user.id)
        self.cancel_resets(user.id)
        forget_channels(self.db, user.id)
        record(self.db, "sign_in_renewed", "user", user.id)

    def clear_lockout(self, username: str) -> None:
        """The lockout after wrong passwords ends for this login."""
        self.db.execute(
            delete(LoginAttempt).where(
                LoginAttempt.username == username, LoginAttempt.success.is_(False)
            )
        )

    # ---- the user's own sessions ("signed in on these devices") -------------------------
    def sessions(self, user_id: str) -> list[UserSession]:
        """Full (not pending) sessions that have not expired, most recently used first."""
        return list(
            self.db.scalars(
                select(UserSession)
                .where(
                    UserSession.user_id == user_id,
                    UserSession.pending_2fa.is_(False),
                    UserSession.expires_at > utcnow(),
                )
                .order_by(UserSession.last_seen_at.desc())
            )
        )

    def revoke_session(self, user: User, public_id: str, *, current: str) -> bool:
        """End one other session of the user, found by its public id. False: no such
        session (or it is the current one, which ends through logout)."""
        target = next(
            (s for s in self.sessions(user.id) if s.public_id == public_id and s.id != current),
            None,
        )
        if target is None:
            return False
        self.db.delete(target)
        record(self.db, "session_revoked", "user", user.id, summary="one")
        self.db.commit()
        return True

    def revoke_others(self, user: User, *, current: str) -> int:
        """End every session of the user except the current one; returns how many."""
        count = sum(1 for s in self.sessions(user.id) if s.id != current)
        self.revoke_all(user.id, except_session=current)
        if count:
            record(self.db, "session_revoked", "user", user.id, summary=f"others={count}")
        self.db.commit()
        return count

    # ---- passwords --------------------------------------------------------------------
    def check_policy(self, password: str, user: User) -> list[str]:
        return password_policy_errors(
            password,
            min_length=self.settings.password_min_length,
            username=user.username,
            names=guessable_names(self.db, self.settings, user),
        )

    def change_password(
        self, user: User, current: str, new: str, *, keep_session: str | None, ip: str = ""
    ) -> list[str]:
        """``ip``: a wrong current password counts as a failed sign-in from there."""
        session = self.db.get(UserSession, keep_session) if keep_session else None
        if problem := self.ask_password(user, current, ip, session):
            return [problem]
        errors = self.check_policy(new, user)
        if errors:
            let_go(self.db)
            return errors
        user.password_hash = hash_password(new)
        user.must_change_password = False
        record(self.db, "password_change", "user", user.id)
        self.revoke_all(user.id, except_session=keep_session)
        self.cancel_resets(user.id)
        self.db.commit()
        return []


def sign(secret: str, value: str) -> str:
    return hmac.new(secret.encode(), value.encode(), hashlib.sha256).hexdigest()


def tokens_equal(a: str | None, b: str | None) -> bool:
    return bool(a) and bool(b) and hmac.compare_digest(str(a), str(b))
