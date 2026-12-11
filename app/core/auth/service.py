"""Authentication: credential checks, login throttling, server-side sessions."""

from __future__ import annotations

import hashlib
import hmac
import secrets
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta

from sqlalchemy import delete, func, select
from sqlalchemy.orm import Session

from app.core.audit.service import record
from app.core.auth.passwords import (
    hash_password,
    needs_rehash,
    password_policy_errors,
    verify_password,
)
from app.core.config import Settings
from app.core.context import Actor, acting_as
from app.core.db import utcnow
from app.core.models import LoginAttempt, Role, User, UserSession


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


class AuthService:
    def __init__(self, db: Session, settings: Settings) -> None:
        self.db = db
        self.settings = settings

    # ---- throttling -------------------------------------------------------------------
    def _recent_failures(self, *, username: str | None = None, ip: str | None = None) -> int:
        since = utcnow() - timedelta(minutes=self.settings.login_lockout_minutes)
        stmt = (
            select(func.count())
            .select_from(LoginAttempt)
            .where(LoginAttempt.created_at >= since, LoginAttempt.success.is_(False))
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
        if self.is_locked(uname, ip):
            with acting_as(Actor(None, None, None, None, ip=ip)):
                record(self.db, "login_locked", "user", None, summary=uname)
            self.db.commit()
            raise AuthError("auth.login.locked")

        user = self.db.scalar(select(User).where(User.username == uname, User.deleted_at.is_(None)))
        ok = verify_password(user.password_hash if user else None, password)
        if user is None or not ok or not user.is_active or not user.memberships:
            self.db.add(LoginAttempt(username=uname, ip=ip, success=False))
            with acting_as(Actor(None, None, None, None, ip=ip)):
                record(self.db, "login_failed", "user", user.id if user else None)
            self.db.commit()
            raise AuthError("auth.login.invalid")

        if needs_rehash(user.password_hash):
            user.password_hash = hash_password(password)
        self.db.add(LoginAttempt(username=uname, ip=ip, success=True))
        return user

    def create_session(self, user: User, club_id: str, ip: str) -> str:
        token = secrets.token_urlsafe(32)
        now = utcnow()
        self.db.add(
            UserSession(
                id=hash_token(token),
                user_id=user.id,
                club_id=club_id,
                csrf_token=secrets.token_urlsafe(32),
                created_at=now,
                expires_at=now + timedelta(hours=self.settings.session_ttl_hours),
                last_seen_at=now,
                pending_2fa=user.totp_enabled,
            )
        )
        user.last_login_at = now
        role = user.role_in(club_id)
        with acting_as(Actor(user.id, user.display_name, club_id, role, ip=ip)):
            record(self.db, "login", "user", user.id)
        # Opportunistic cleanup of expired sessions.
        self.db.execute(delete(UserSession).where(UserSession.expires_at < now))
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
        membership = next((m for m in user.memberships if m.club_id == sess.club_id), None)
        if membership is None:
            return None
        # Sliding expiration, throttled to one write per minute.
        if (now - _aware(sess.last_seen_at)).total_seconds() > 60:
            sess.last_seen_at = now
            sess.expires_at = now + timedelta(hours=self.settings.session_ttl_hours)
            self.db.commit()
        return ResolvedSession(sess, user, Role(membership.role), membership.athlete_id)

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

    # ---- passwords --------------------------------------------------------------------
    def check_policy(self, password: str, username: str) -> list[str]:
        return password_policy_errors(
            password, min_length=self.settings.password_min_length, username=username
        )

    def change_password(
        self, user: User, current: str, new: str, *, keep_session: str | None
    ) -> list[str]:
        if not verify_password(user.password_hash, current):
            return ["auth.password.current_wrong"]
        errors = self.check_policy(new, user.username)
        if errors:
            return errors
        user.password_hash = hash_password(new)
        user.must_change_password = False
        record(self.db, "password_change", "user", user.id)
        self.revoke_all(user.id, except_session=keep_session)
        self.db.commit()
        return []


def sign(secret: str, value: str) -> str:
    return hmac.new(secret.encode(), value.encode(), hashlib.sha256).hexdigest()


def tokens_equal(a: str | None, b: str | None) -> bool:
    return bool(a) and bool(b) and hmac.compare_digest(str(a), str(b))
