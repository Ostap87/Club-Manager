"""Known devices and the notice about a sign-in from a new one.

A browser that signs in gets a random cookie (``DEVICE_COOKIE``); the database keeps only
its hash, taken together with the account, so two accounts of one browser cannot be told
to share it. Nothing about the browser is measured: its kind is the words the list of
sessions shows ("Chrome, Windows").

* The browser is known: nothing happens.
* It is new: the person is told in the program (on the other devices) and by every way
  that reaches the account (mail, Telegram), with the time and the kind of the device,
  never the network address. At most ``MAX_MESSAGES`` messages a day go out.
* The account has no known device and no other open session (the first sign-in ever, or
  the first one after the upgrade): the browser is remembered in silence.

The message has a link «Це не я». Opening it only shows a page; its button (POST, with
the CSRF token) ends every session, forgets the device, puts back the address and the
channels changed from it (:mod:`app.core.auth.sign_in_changes`) and sends a link for a new
password by the account's own ways. Two-step sign-in and the recovery codes it never touches:
whoever still reads a former mailbox must not take the protection away. They go back by the
answer inside the program, given from a session on a known device. The link works once, for
``ALARM_DAYS`` days, and gives nothing to a stranger who gets hold of it: the page never
shows the link for the new password, and a browser where somebody else is signed in is refused.
"""

from __future__ import annotations

import logging
import re
import secrets
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta

from fastapi import Request
from fastapi.responses import Response
from sqlalchemy import delete, func, select, update
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session
from starlette.background import BackgroundTask

from app.core.audit.service import record
from app.core.auth import sign_in_changes
from app.core.auth.account_lock import hold_account, let_go
from app.core.auth.passwords import hash_password, verify_password
from app.core.auth.reset import (
    OutgoingMail,
    OutgoingNotice,
    PasswordResetService,
    email_letters,
    send_letters,
)
from app.core.auth.service import AuthService, ResolvedSession, describe_user_agent, hash_token
from app.core.config import Settings
from app.core.context import Actor, acting_as
from app.core.db import lately, utcnow
from app.core.models import KnownDevice, User, UserSession

log = logging.getLogger("scm.auth")

DEVICE_COOKIE = "scm_device"
COOKIE_SECONDS = 400 * 24 * 3600  # the longest a browser keeps a cookie
ALARM_PATH = "/sign-in/not-me/"
ALARM_DAYS = 7
# How long the notice stands in the program when nobody answers it.
NOTICE_DAYS = 30
MAX_MESSAGES = 3  # a day, for one account
MAX_DEVICES = 30  # of one account; the ones that never came back go first
_TOKEN = re.compile(r"[A-Za-z0-9_-]{43}")

Letters = list[OutgoingMail | OutgoingNotice]


def _aware(dt: datetime) -> datetime:
    return dt if dt.tzinfo else dt.replace(tzinfo=UTC)


def device_hash(user_id: str, token: str) -> str:
    return hash_token(f"{user_id}:{token}")


# ---- signing in ------------------------------------------------------------------------------


def signed_in(
    request: Request,
    response: Response,
    db: Session,
    settings: Settings,
    session_token: str,
    *,
    just_set_up: bool = False,
) -> None:
    """Call it after ``set_session_cookie`` wherever a session begins. A session that still
    waits for its second step does nothing. ``just_set_up``: the sign-in set two-step
    sign-in up on its way. A failure here never stops the sign-in."""
    resolved = AuthService(db, settings).resolve(session_token)
    if resolved is None or resolved.session.pending_2fa:
        return
    sent = request.cookies.get(DEVICE_COOKIE) or ""
    token = sent if _TOKEN.fullmatch(sent) else secrets.token_urlsafe(32)
    try:
        letters = _remember(db, settings, resolved, token)
        if just_set_up and resolved.session.device_id:
            sign_in_changes.adopt(db, resolved.user.id, resolved.session.device_id)
            db.commit()
    except SQLAlchemyError:
        db.rollback()
        log.exception("The device of a sign-in could not be remembered")
        return
    response.set_cookie(
        DEVICE_COOKIE,
        token,
        httponly=True,
        secure=settings.secure_cookies,
        samesite="lax",
        max_age=COOKIE_SECONDS,
        path="/",
    )
    if letters:
        response.background = BackgroundTask(send_letters, letters, settings)


def _remember(db: Session, settings: Settings, auth: ResolvedSession, token: str) -> Letters:
    user, session = auth.user, auth.session
    now = utcnow()
    # One sign-in of the account at a time: the same browser twice is one device.
    hold_account(db, user)
    hashed = device_hash(user.id, token)
    mine = select(KnownDevice).where(KnownDevice.user_id == user.id)
    row = db.scalar(mine.where(KnownDevice.token_hash == hashed))
    if row is not None:
        row.last_seen_at = now
        row.sign_ins += 1
        session.device_id = row.id
        db.commit()
        return []
    known = db.scalar(select(func.count()).select_from(mine.subquery())) or 0
    elsewhere = any(s.id != session.id for s in AuthService(db, settings).sessions(user.id))
    kind = describe_user_agent(session.user_agent)[:60]
    row = KnownDevice(user_id=user.id, token_hash=hashed, kind=kind, created_at=now)
    row.last_seen_at = now
    db.add(row)
    alarm = None
    if known or elsewhere:
        # The messages of the last day, by the end of their links.
        works = timedelta(days=ALARM_DAYS)
        told = db.scalar(
            select(func.count())
            .select_from(KnownDevice)
            .where(
                KnownDevice.user_id == user.id,
                # Not those of a clock that was far ahead: they would silence the notices.
                lately(KnownDevice.alarm_expires_at, timedelta(days=1), now + works),
            )
        )
        row.noticed_at = now
        if (told or 0) < MAX_MESSAGES:
            alarm = secrets.token_urlsafe(32)
            row.alarm_hash = hash_token(alarm)
            row.alarm_expires_at = now + works
        with acting_as(_actor(auth)):
            record(db, "login_new_device", "user", user.id, summary=kind or None)
    db.flush()
    session.device_id = row.id
    _forget_surplus(db, user.id, keep=row.id)
    db.commit()
    return _letters(db, settings, user, kind, now, alarm) if alarm else []


def _actor(auth: ResolvedSession) -> Actor:
    user = auth.user
    return Actor(user.id, user.display_name, auth.session.club_id, auth.role, ip=auth.session.ip)


def _forget_surplus(db: Session, user_id: str, *, keep: str) -> None:
    """A program that signs in without keeping its cookies makes a device each time: the
    oldest nobody answered about go first, the browsers people really use last. A device
    whose link «Це не я» still works is never dropped; there are few of them, as only
    ``MAX_MESSAGES`` links a day are made and each works for ``ALARM_DAYS`` days."""
    rows = db.scalars(select(KnownDevice).where(KnownDevice.user_id == user_id)).all()
    surplus = len(rows) - MAX_DEVICES
    if surplus > 0:
        others = [r for r in rows if r.id != keep and not sign_in_changes.link_works(r)]
        others.sort(
            key=lambda r: (
                not (_fresh(r) and r.sign_ins == 1),
                r.sign_ins > 1,
                _aware(r.last_seen_at),
            )
        )
        for row in others[:surplus]:
            db.delete(row)


def _letters(
    db: Session, settings: Settings, user: User, kind: str, when: datetime, alarm: str
) -> Letters:
    svc = PasswordResetService(db, settings)
    t = svc.t

    def text(club_id: str) -> str:
        lines = [
            t.gettext("auth.reset.mail.greeting"),
            "",
            t.gettext(
                "auth.device.mail.body",
                username=user.username,
                club=svc.club_name(club_id),
                at=svc.local_time(when, club_id),
                device=kind or t.gettext("auth.sessions.unknown_device"),
            ),
            "",
            t.gettext("auth.device.mail.you"),
            "",
        ]
        if settings.public_url:
            lines += [
                t.gettext("auth.device.mail.not_you"),
                f"{settings.public_url.rstrip('/')}{ALARM_PATH}{alarm}",
            ]
        else:
            lines.append(t.gettext("auth.device.mail.not_you_no_link"))
        return "\n".join(lines)

    return svc.messages(user, "auth.device.mail.subject", text)


# ---- the notice in the program ------------------------------------------------------------------


def _fresh(row: KnownDevice) -> bool:
    """A notice nobody has answered yet."""
    return (
        row.noticed_at is not None
        and row.answered_at is None
        and _aware(row.noticed_at) > utcnow() - timedelta(days=NOTICE_DAYS)
    )


def notices(db: Session, user_id: str, session: UserSession) -> list[KnownDevice]:
    """New devices this session may answer about, the newest first. Not the new device
    itself, nor another one nobody has vouched for: whoever signed in with a stolen
    password must not be able to say «Це я», however long nobody answered about it. The
    session's own browser came earlier and is not in question itself."""
    rows = db.scalars(
        select(KnownDevice)
        .where(
            KnownDevice.user_id == user_id,
            KnownDevice.noticed_at.is_not(None),
            KnownDevice.answered_at.is_(None),
        )
        .order_by(KnownDevice.created_at.desc())
    ).all()
    rows = [r for r in rows if _fresh(r)]
    if not rows:
        return []
    own = db.get(KnownDevice, session.device_id) if session.device_id else None
    if own is None and session.device_id:
        return []  # forgotten as one too many (``_forget_surplus``): nothing says whose it is
    if own is not None and own.noticed_at is not None and own.answered_at is None:
        return []
    since = own.created_at if own is not None else session.created_at
    return [r for r in rows if _aware(r.created_at) > _aware(since)]


def asked(db: Session, auth: ResolvedSession, device_id: str) -> KnownDevice:
    found = next((r for r in notices(db, auth.user.id, auth.session) if r.id == device_id), None)
    if found is None:
        raise LookupError(device_id)
    return found


@dataclass(frozen=True)
class Answer:
    """What came of «Це не я»."""

    # i18n keys of a refusal: nothing has happened.
    errors: tuple[str, ...] = ()
    # The link for a new password was sent and the old password is dead.
    sent: bool = False
    # Keys of the channels (Telegram) that could not be linked again as before.
    lost: tuple[str, ...] = ()
    # Two-step sign-in or the recovery codes were changed from the device and stay so.
    second_step_kept: bool = False
    # To send after answering: the address went back, told to both addresses.
    letters: tuple[OutgoingMail, ...] = ()


def mine(db: Session, auth: ResolvedSession, device_id: str) -> None:
    """«Це я»: the device is the person's own. LookupError: not this session's to answer."""
    row = asked(db, auth, device_id)
    row.answered_at = utcnow()
    row.alarm_hash = None
    db.commit()


def not_mine(
    db: Session,
    settings: Settings,
    auth: ResolvedSession,
    device_id: str,
    current: str,
    new: str,
    ip: str,
) -> Answer:
    """«Це не я» of a signed-in person, in one step: the other sessions end, what was
    changed from the device goes back, and the new password is set, so the old one does
    not work for a moment longer. A session from before the devices were remembered does
    not touch two-step sign-in: nothing says whose it is. LookupError: not this session's
    to answer."""
    user = auth.user
    service = AuthService(db, settings)
    asked(db, auth, device_id)
    errors: list[str] = []
    hashed = ""

    def prepare() -> None:
        nonlocal errors, hashed
        errors = service.check_policy(new, user)
        if not errors and verify_password(user.password_hash, new):
            errors = ["auth.password.same"]
        hashed = "" if errors else hash_password(new)

    if problem := service.ask_password(user, current, ip, auth.session, prepare):
        return Answer((problem,))
    try:
        row = asked(db, auth, device_id)  # once more, now that the account is held
    except LookupError:
        let_go(db)
        raise
    if errors:
        let_go(db)
        return Answer(tuple(errors))
    service.revoke_all(user.id, except_session=auth.session.id)
    service.cancel_resets(user.id)
    address = user.email
    undone = sign_in_changes.undo(db, user, row, second_step=auth.session.device_id is not None)
    _settle(db, row, undone.kept)
    user.password_hash = hashed
    user.must_change_password = False
    auth.session.confirmed_at = utcnow()
    record(db, "login_not_mine", "user", user.id)
    record(db, "password_change", "user", user.id)
    db.commit()
    return Answer(
        lost=undone.lost,
        second_step_kept=bool(undone.kept),
        letters=_moved(db, settings, user, address, auth.session.club_id),
    )


def _moved(
    db: Session, settings: Settings, user: User, address: str | None, club_id: str
) -> tuple[OutgoingMail, ...]:
    if user.email == address:
        return ()
    return tuple(email_letters(db, settings, user, address, club_id, returned=True))


def _settle(db: Session, row: KnownDevice, kept: frozenset[str]) -> None:
    """The device is forgotten, and so is every later one nobody has vouched for: whoever
    comes back is new again. The row of a later one stays while its own link works, since
    what was changed from there goes back by that link; its cookie is worth nothing. So does
    the row of a device whose change of the second step stays (``kept``), with its notice:
    a session on a known device can still answer about it. What a forgotten one changed
    stays in doubt (``sign_in_changes.refuse``)."""
    later = db.scalars(
        select(KnownDevice).where(
            KnownDevice.user_id == row.user_id,
            KnownDevice.id != row.id,
            KnownDevice.created_at >= _aware(row.created_at),
            KnownDevice.answered_at.is_(None),
        )
    ).all()
    for other in later:
        if sign_in_changes.link_works(other) or other.id in kept:
            other.token_hash = hash_token(secrets.token_urlsafe(32))
        else:
            sign_in_changes.refuse(db, other)
            db.delete(other)
    if row.id in kept:
        row.token_hash = hash_token(secrets.token_urlsafe(32))
        row.alarm_hash = row.alarm_expires_at = None
        return
    db.execute(
        delete(KnownDevice)
        .where(KnownDevice.id == row.id)
        .execution_options(synchronize_session=False)
    )


# ---- the link in the message -------------------------------------------------------------------


def find_alarm(db: Session, token: str) -> tuple[KnownDevice, User] | None:
    """The device and the account of a link that still works."""
    if not _TOKEN.fullmatch(token or ""):
        return None
    row = db.scalar(select(KnownDevice).where(KnownDevice.alarm_hash == hash_token(token)))
    if row is None or row.alarm_expires_at is None or _aware(row.alarm_expires_at) <= utcnow():
        return None
    user = db.get(User, row.user_id)
    if user is None or user.deleted_at is not None or not user.is_active or not user.memberships:
        return None
    return row, user


def raise_alarm(db: Session, settings: Settings, token: str, ip: str) -> Answer | None:
    """«Це не я» by the link. None: the link does not work (any more). Not ``sent``: there
    was no way to send a link for a new password, so the old one still works and the
    person must change it at once."""
    found = find_alarm(db, token)
    if found is None:
        return None
    row, user = found
    hold_account(db, user)
    claimed = db.execute(
        update(KnownDevice)
        .where(KnownDevice.id == row.id, KnownDevice.alarm_hash == hash_token(token))
        .values(alarm_hash=None)
        .execution_options(synchronize_session=False)
    )
    if claimed.rowcount != 1:  # type: ignore[attr-defined]
        db.rollback()
        return None
    service = AuthService(db, settings)
    service.revoke_all(user.id)
    service.cancel_resets(user.id)
    club_id = user.memberships[0].club_id
    with acting_as(Actor(None, None, club_id, None, ip=ip)):
        address = user.email
        undone = sign_in_changes.undo(db, user, row, second_step=False)
        _settle(db, row, undone.kept)
        record(db, "login_not_mine", "user", user.id, club_id=club_id)
        resets = PasswordResetService(db, settings)
        link = resets.shut_after_alarm(user, ip)
        db.commit()
        sent = link is not None and resets.send_after_alarm(user, link)
        return Answer(
            sent=sent,
            lost=undone.lost,
            second_step_kept=bool(undone.kept),
            letters=_moved(db, settings, user, address, club_id),
        )


__all__ = [
    "ALARM_PATH",
    "DEVICE_COOKIE",
    "Answer",
    "asked",
    "find_alarm",
    "mine",
    "not_mine",
    "notices",
    "raise_alarm",
    "signed_in",
]
