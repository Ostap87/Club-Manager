"""A way into a new browser when the day has taken its number of new devices.

An account without two-step sign-in takes ``Settings.new_devices_per_day`` new browsers a
day (:mod:`app.core.auth.devices`); whoever knows its password could use them up and keep
the person out of every new browser. So the refusal, which only the right password gets,
offers a letter with a link, sent to the address the account stands by: never one that a
new device nobody has vouched for set (``sign_in_changes.standing_email``).

* The browser that was refused gets a random cookie (``PASS_COOKIE``); only its hash is
  kept, with the account.
* The link in the letter shows a page; its button (POST, with the CSRF token) says yes to
  that browser. It lets nobody in by itself: the browser signs in with the password once
  more. So neither the letter alone nor the password alone is enough.
* The link and the leave it gives work once, for ``LINK_MINUTES`` from the letter. Only the
  hash of the token is kept, and the access log shows ``/login/new-device/***``.
* Any change of the account's credentials ends them (``AuthService.cancel_resets``); the
  rows stay for the day, as the count of the letters.
* No more than ``LETTERS_A_DAY`` letters a day go to one account.
"""

from __future__ import annotations

import logging
import re
import secrets
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta

from sqlalchemy import delete, func, select, update
from sqlalchemy.orm import Session

from app.core.audit.service import record
from app.core.auth import sign_in_changes
from app.core.auth.account_lock import hold_account, let_go
from app.core.auth.reset import OutgoingMail, PasswordResetService
from app.core.auth.service import describe_user_agent, hash_token
from app.core.config import Settings
from app.core.context import Actor, acting_as
from app.core.db import lately, utcnow
from app.core.mailer import mailer_for
from app.core.models import DevicePass, User

PASS_COOKIE = "scm_new_device"  # noqa: S105 - the name of a cookie
LINK_PATH = "/login/new-device/"
LINK_MINUTES = 30
LETTERS_A_DAY = 3
# Refusals of one account in a day that still get an offer: the table stays small.
OFFERS_A_DAY = 20
DAY = timedelta(days=1)
_TOKEN = re.compile(r"[A-Za-z0-9_-]{43}")
_TOKEN_IN_PATH = re.compile("(" + re.escape(LINK_PATH) + r")[^/?#\s\"]+")

SENT, LIMIT = "sent", "limit"


@dataclass(frozen=True)
class Sent:
    state: str  # SENT or LIMIT
    letters: tuple[OutgoingMail, ...] = ()


def _recent(at: datetime) -> bool:
    """Within the time a link works, as ``lately``: not from a clock that was far ahead."""
    at = at if at.tzinfo else at.replace(tzinfo=UTC)
    return abs(utcnow() - at) <= timedelta(minutes=LINK_MINUTES)


def _mail(db: Session, settings: Settings, user: User) -> tuple[str, str] | None:
    """(club, address) the letter would go from and to, or None: nothing can be sent."""
    address = sign_in_changes.standing_email(db, user)
    if not address or not settings.public_url:
        return None
    club_id = PasswordResetService(db, settings)._mail_club(user)
    if club_id is None or mailer_for(db, settings, club_id) is None:
        return None
    return club_id, address


def offer(
    db: Session, settings: Settings, user: User, user_agent: str, cookie: str | None
) -> str | None:
    """The right password came from a browser over the day's limit: the token for its
    cookie when a letter can be asked for, None when there is nobody to send it to (the
    page then says to ask the administrator). A browser that was offered one already
    (``cookie``) keeps it, with the letter it may have asked for. The caller holds the
    account. Not committed."""
    now = utcnow()
    standing = _asked(db, cookie)
    if cookie and standing is not None and standing.user_id == user.id:
        return cookie
    db.execute(
        delete(DevicePass)
        .where(DevicePass.user_id == user.id, DevicePass.created_at < now - DAY)
        .execution_options(synchronize_session=False)
    )
    if _mail(db, settings, user) is None:
        return None
    today = db.scalar(
        select(func.count())
        .select_from(DevicePass)
        .where(DevicePass.user_id == user.id, lately(DevicePass.created_at, DAY, now))
    )
    if (today or 0) >= OFFERS_A_DAY:
        return None
    token = secrets.token_urlsafe(32)
    db.add(
        DevicePass(
            user_id=user.id,
            browser_hash=hash_token(token),
            kind=describe_user_agent(user_agent)[:60],
            created_at=now,
        )
    )
    return token


def _asked(db: Session, cookie: str | None) -> DevicePass | None:
    """The row of the browser that shows this cookie, while its offer stands."""
    if not cookie or not _TOKEN.fullmatch(cookie):
        return None
    row = db.scalar(select(DevicePass).where(DevicePass.browser_hash == hash_token(cookie)))
    if row is None or row.used_at is not None:
        return None
    return row if _recent(row.created_at) else None


def send(db: Session, settings: Settings, cookie: str | None, ip: str) -> Sent | None:
    """The refused browser asks for the letter. None: it was offered none (or the offer is
    over). Commits; the letters go out after the answer."""
    row = _asked(db, cookie)
    user = db.get(User, row.user_id) if row is not None else None
    if row is None or user is None or row.sent_at is not None:
        return None
    hold_account(db, user)
    db.refresh(row)
    now = utcnow()
    way = _mail(db, settings, user)
    if row.used_at is not None or row.sent_at is not None or way is None:
        let_go(db)
        return None
    sent = db.scalar(
        select(func.count())
        .select_from(DevicePass)
        .where(DevicePass.user_id == user.id, lately(DevicePass.sent_at, DAY, now))
    )
    if (sent or 0) >= LETTERS_A_DAY:
        let_go(db)
        return Sent(LIMIT)
    club_id, address = way
    token = secrets.token_urlsafe(32)
    row.link_hash = hash_token(token)
    row.sent_at = now
    with acting_as(Actor(user.id, user.display_name, club_id, None, ip=ip)):
        record(db, "login_new_device", "user", user.id, summary="link sent")
    svc = PasswordResetService(db, settings)
    t = svc.t
    text = "\n".join(
        [
            t.gettext("auth.reset.mail.greeting"),
            "",
            t.gettext(
                "auth.device.pass_mail.body",
                username=user.username,
                club=svc.club_name(club_id),
                device=row.kind or t.gettext("auth.sessions.unknown_device"),
                at=svc.local_time(now, club_id),
            ),
            "",
            t.gettext("auth.device.pass_mail.you", minutes=LINK_MINUTES),
            f"{settings.public_url.rstrip('/') if settings.public_url else ''}{LINK_PATH}{token}",
            "",
            t.gettext("auth.device.pass_mail.not_you"),
        ]
    )
    subject = t.gettext("auth.device.pass_mail.subject", club=svc.club_name(club_id))
    db.commit()
    return Sent(SENT, (OutgoingMail(club_id, address, subject, text),))


def find(db: Session, token: str) -> DevicePass | None:
    """The request the link of a letter belongs to, while the link works."""
    if not _TOKEN.fullmatch(token):
        return None
    row = db.scalar(select(DevicePass).where(DevicePass.link_hash == hash_token(token)))
    if row is None or row.sent_at is None or row.used_at is not None:
        return None
    return row if _recent(row.sent_at) else None


def allow(db: Session, token: str, ip: str) -> bool:
    """The button of the link: the browser that asked may sign in. Once. Commits."""
    found = find(db, token)
    user = db.get(User, found.user_id) if found is not None else None
    if found is None or user is None:
        return False
    hold_account(db, user)
    claimed = db.execute(
        update(DevicePass)
        .where(DevicePass.id == found.id, DevicePass.link_hash == hash_token(token))
        .values(link_hash=None, confirmed_at=utcnow())
        .execution_options(synchronize_session=False)
    )
    if claimed.rowcount != 1:  # type: ignore[attr-defined]
        let_go(db)
        return False
    club_id = user.memberships[0].club_id if user.memberships else None
    with acting_as(Actor(user.id, user.display_name, club_id, None, ip=ip)):
        record(db, "login_new_device", "user", user.id, summary="link allowed")
    db.commit()
    return True


def leave(db: Session, user: User, cookie: str | None) -> bool:
    """The browser with this cookie was told yes by the link: it signs in now, and the
    leave is used up. The caller holds the account. Not committed."""
    row = _asked(db, cookie)
    if row is None or row.user_id != user.id or row.confirmed_at is None or row.sent_at is None:
        return False
    if not _recent(row.sent_at):
        return False
    row.used_at = utcnow()
    return True


class MaskPassToken(logging.Filter):
    """``GET /login/new-device/<token>`` in the access log becomes
    ``GET /login/new-device/***``, like the other links that work until they are used."""

    def filter(self, record: logging.LogRecord) -> bool:
        if isinstance(record.args, tuple):
            record.args = tuple(
                _TOKEN_IN_PATH.sub(r"\1***", a) if isinstance(a, str) else a for a in record.args
            )
        if isinstance(record.msg, str):
            record.msg = _TOKEN_IN_PATH.sub(r"\1***", record.msg)
        return True


def install_log_mask() -> None:
    logger = logging.getLogger("uvicorn.access")
    if not any(isinstance(f, MaskPassToken) for f in logger.filters):
        logger.addFilter(MaskPassToken())


__all__ = [
    "LETTERS_A_DAY",
    "LIMIT",
    "LINK_MINUTES",
    "LINK_PATH",
    "PASS_COOKIE",
    "SENT",
    "MaskPassToken",
    "Sent",
    "allow",
    "find",
    "install_log_mask",
    "leave",
    "offer",
    "send",
]
