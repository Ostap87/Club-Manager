"""Confirming again before what matters most: the password or a code, once more.

A session that was left open must not be enough to change rights, take the personal data
of the whole club away or restore a copy. A route that does such a thing asks for
:data:`Confirmed` as its last parameter::

    from app.core.auth.confirm import Confirmed

    @web.post("/...")
    def save(..., _confirmed: Confirmed) -> Response:

It passes for ``CONFIRM_MINUTES`` minutes after the person signed in or confirmed
(``user_session.confirmed_at``); otherwise it raises :class:`ConfirmationRequired`:

* the API answers 403 ``{"detail": "confirmation_required", "confirm_url": ...}``: send
  the password or a code to ``POST /api/v1/auth/confirm`` and repeat the request;
* a page asks in a dialog before it sends anything (``static/js/confirm-again.js``: a form
  or a link with ``data-confirm-again``; HTMX requests by themselves), so what was typed
  stays. Without scripts the refused form comes back inside a page that asks for the
  password and sends the same fields again (``CONFIRM_FIELD``).

Wrong tries are counted with the wrong passwords of the sign-in, by the same limits, but
for this address and this session: wrong passwords from elsewhere are not in the way.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import Annotated

from fastapi import Depends, Request
from sqlalchemy.orm import Session
from starlette.concurrency import run_in_threadpool

from app.core.audit.service import record
from app.core.auth import totp
from app.core.auth.account_lock import hold_own_account, let_go
from app.core.auth.deps import ActorDep, Auth, DbSession, SettingsDep, client_ip
from app.core.auth.passwords import verify_password
from app.core.auth.service import AuthService, ResolvedSession
from app.core.auth.twofactor import TwoFactorService
from app.core.config import Settings
from app.core.context import Actor, acting_as
from app.core.db import utcnow
from app.core.models import User, UserSession

CONFIRM_MINUTES = 10
CONFIRM_FIELD = "confirm_again_secret"
CONFIRM_PATH = "/account/confirm"
CONFIRM_API = "/api/v1/auth/confirm"
CONFIRM_HEADER = "X-Confirm-Again"
_FORMS = ("application/x-www-form-urlencoded", "multipart/form-data")


class ConfirmationRequired(Exception):
    """``error``: the i18n key of why the secret sent with the request was refused."""

    def __init__(self, error: str | None = None) -> None:
        super().__init__(error or "confirmation_required")
        self.error = error


def confirmed_until(session: UserSession) -> datetime | None:
    """Until when the session counts as confirmed; None when it does not now."""
    at = session.confirmed_at
    if at is None:
        return None
    at = at if at.tzinfo else at.replace(tzinfo=UTC)
    until = at + timedelta(minutes=CONFIRM_MINUTES)
    # A moment still to come (the clock was set back) is not trusted.
    return until if at <= utcnow() < until else None


def _right(db: Session, settings: Settings, user: User, secret: str) -> bool:
    code = totp.normalize_code(secret)
    if user.totp_enabled and len(code) == totp.DIGITS and code.isdigit():
        return TwoFactorService(db, settings).check_second_factor(user, code)
    if verify_password(user.password_hash, secret):
        return True
    return user.totp_enabled and TwoFactorService(db, settings).check_second_factor(user, secret)


def confirm(
    db: Session, settings: Settings, auth: ResolvedSession, secret: str, ip: str
) -> str | None:
    """Check the password, a code of the app or a recovery code and mark the session.
    Returns the i18n key of the refusal, or None. Commits."""
    user = auth.user
    service = AuthService(db, settings)
    who = Actor(user.id, user.display_name, auth.session.club_id, auth.role, ip=ip)
    hold_own_account(db, user)
    if service.too_many_tries(user, ip, auth.session):
        with acting_as(who):
            record(db, "login_locked", "user", user.id)
        db.commit()
        return "auth.login.locked"
    with acting_as(who):
        ok = bool(secret) and _right(db, settings, user, secret)
    if not ok:
        let_go(db)
        service.record_failure(user, ip, "confirm_failed", auth.session)
        return "auth.confirm.wrong"
    auth.session.confirmed_at = utcnow()
    db.commit()
    return None


async def _sent_secret(request: Request) -> str | None:
    if not request.headers.get("content-type", "").startswith(_FORMS):
        return None
    value = (await request.form()).get(CONFIRM_FIELD)
    return value[:1024] if isinstance(value, str) else None


async def check_confirmed(
    request: Request, db: Session, settings: Settings, auth: ResolvedSession
) -> None:
    """The check itself, for a dependency that needs it only for some requests."""
    if confirmed_until(auth.session) is not None:
        return
    secret = await _sent_secret(request)
    if secret is None:
        raise ConfirmationRequired()
    error = await run_in_threadpool(confirm, db, settings, auth, secret, client_ip(request))
    if error is not None:
        raise ConfirmationRequired(error)


async def require_confirmed(
    request: Request, db: DbSession, settings: SettingsDep, auth: Auth, _actor: ActorDep
) -> None:
    await check_confirmed(request, db, settings, auth)


def ensure_confirmed(auth: ResolvedSession) -> None:
    """The same inside an API route, where only some requests need it."""
    if confirmed_until(auth.session) is None:
        raise ConfirmationRequired()


Confirmed = Annotated[None, Depends(require_confirmed)]


__all__ = [
    "CONFIRM_API",
    "CONFIRM_FIELD",
    "CONFIRM_HEADER",
    "CONFIRM_MINUTES",
    "CONFIRM_PATH",
    "ConfirmationRequired",
    "Confirmed",
    "check_confirmed",
    "confirm",
    "confirmed_until",
    "ensure_confirmed",
    "require_confirmed",
]
