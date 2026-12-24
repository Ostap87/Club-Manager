"""Password reset by a link sent by e-mail and through other channels (Telegram).

A person who forgot the password asks for a link with the login name or the account's
e-mail address. The answer never says whether an account matched (no enumeration). Each
matching account gets a token: random, stored as SHA-256 only, valid for
``SCM_PASSWORD_RESET_MINUTES`` (30), usable once; a newer request cancels the older
tokens of the account. Requests are counted in ``password_reset`` (per account and per
network address, one hour), never in memory.

A reset sets the new password, signs the account out everywhere, cancels the other
tokens, clears the lockout of the login and is audited. Two-step sign-in stays on.

Mail goes through :mod:`app.core.mailer`. The same link also goes through every other
channel that reaches the account (:mod:`app.core.auth.reset_channels`, extension point
``core.reset_channel``: the Telegram chat the person linked). Without a mailer and
without another channel for any club nothing is sent and the feature is hidden.

An administrator may start the same reset for a person of the club (requirement 4.3,
:meth:`PasswordResetService.send_for`): the link goes to the person by the same ways and
under the same rules, never to the administrator, who only learns where it went. Who may
do it for whom is decided by the caller (``UserAdminService.send_reset_link``).
"""

from __future__ import annotations

import ipaddress
import logging
import secrets
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta

from sqlalchemy import func, select, update
from sqlalchemy.orm import Session

from app.core import clock
from app.core.audit.service import record
from app.core.auth.account_lock import hold_account
from app.core.auth.email import InvalidEmail, looks_like_email, normalize_email
from app.core.auth.passwords import hash_password, unknown_password_hash
from app.core.auth.reset_channels import ResetChannel, channel_by_key, channels_for, reaching
from app.core.auth.service import AuthService, Restored, hash_token, normalize_username
from app.core.config import Settings
from app.core.context import Actor, acting_as
from app.core.db import lately, utcnow
from app.core.i18n import get_translator
from app.core.mailer import mailer_for
from app.core.models import Club, PasswordReset, User
from app.core.rbac.account_scope import letter_clubs

log = logging.getLogger("scm.auth")

RESET_PATH = "/password/reset/"


def _aware(dt: datetime) -> datetime:
    return dt if dt.tzinfo else dt.replace(tzinfo=UTC)


@dataclass
class OutgoingMail:
    """A message to send after the commit (never logged)."""

    club_id: str
    to: str
    subject: str
    text: str


@dataclass
class OutgoingNotice:
    """A message to an account through another channel (``channel`` is its key), sent
    after the commit; the channel finds the account's address itself (never logged)."""

    club_id: str
    user_id: str
    channel: str
    text: str


@dataclass
class ResetRoute:
    """How a link reaches an account, or why it cannot (``problem``, an i18n key)."""

    mail_club: str | None = None
    others: dict[str, tuple[str, ResetChannel]] = field(default_factory=dict)
    problem: str | None = None


@dataclass
class ResetSent:
    """The channels a link went through ("email" and the keys of the other channels) and
    those that failed. Never the link."""

    sent: list[str]
    failed: list[str]


class ResetLimitReached(Exception):
    """Too many links in the last hour: for the account, or by the administrator."""


EMAIL_CHANNEL = "email"


@dataclass
class _Letter:
    club_id: str
    to: str
    links: list[tuple[str, str]] = field(default_factory=list)  # (login, token)


@dataclass(frozen=True)
class AlarmLink:
    """The link for a new password after «Це не я», ready to be sent, with the hash the
    account had and the one it has while the message is on its way."""

    token: str = field(repr=False)
    club_id: str
    before: str = field(repr=False)
    shut: str = field(repr=False)
    letters: list[OutgoingMail | OutgoingNotice] = field(repr=False)


class PasswordResetService:
    def __init__(self, db: Session, settings: Settings) -> None:
        self.db = db
        self.settings = settings
        self.t = get_translator(settings.default_locale)

    # ---- is the feature on --------------------------------------------------------------

    def available(self) -> bool:
        """Links can be sent: the address of the application is known (links must not be
        built from the request's Host header) and some club has its mail or another
        channel (Telegram) set up."""
        if not self.settings.public_url:
            return False
        return any(
            mailer_for(self.db, self.settings, c) is not None
            or bool(channels_for(self.db, self.settings, c))
            for c in self.db.scalars(select(Club.id))
        )

    def other_channels(
        self, user: User, first: str | None = None
    ) -> dict[str, tuple[str, ResetChannel]]:
        """Channels other than e-mail that reach the account: key -> (club id, channel)."""
        return reaching(self.db, self.settings, self._clubs(user, first), user.id)

    def _clubs(self, user: User, first: str | None = None) -> list[str]:
        """The account's clubs in a stable order: the club ``first``, when it is one of
        them, then the oldest club first."""
        ids = [m.club_id for m in user.memberships]
        clubs = self.db.scalars(
            select(Club.id).where(Club.id.in_(ids)).order_by(Club.created_at, Club.id)
        )
        return sorted(clubs, key=lambda c: c != first)

    def _mail_club(self, user: User, first: str | None = None) -> str | None:
        """The first of the account's clubs whose mail is set up and may carry its link
        (``rbac.account_scope``): its letters go from there and are audited there. None
        when none of them can send."""
        allowed = letter_clubs(user)
        return next(
            (
                c
                for c in self._clubs(user, first)
                if c in allowed and mailer_for(self.db, self.settings, c) is not None
            ),
            None,
        )

    def link(self, token: str) -> str:
        assert self.settings.public_url
        return f"{self.settings.public_url.rstrip('/')}{RESET_PATH}{token}"

    def messages(
        self, user: User, subject_key: str, text: Callable[[str], str]
    ) -> list[OutgoingMail | OutgoingNotice]:
        """One message to the account by every way that reaches it: a letter to its
        address and a notice through each other channel. ``text`` gets the club it goes
        from (its name and its clock). To send after the commit."""
        out: list[OutgoingMail | OutgoingNotice] = []
        mail_club = self._mail_club(user) if user.email else None
        if mail_club is not None and user.email:
            subject = self.t.gettext(subject_key, club=self._club_name(mail_club))
            out.append(OutgoingMail(mail_club, user.email, subject, text(mail_club)))
        for key, (club_id, _channel) in self.other_channels(user).items():
            out.append(OutgoingNotice(club_id, user.id, key, text(club_id)))
        return out

    def club_name(self, club_id: str) -> str:
        return self._club_name(club_id)

    def local_time(self, when: datetime, club_id: str) -> str:
        return self._local_time(when, club_id)

    # ---- asking for a link --------------------------------------------------------------

    def _count(self, *, user_id: str | None = None, ip: str | None = None) -> int:
        asked = lately(PasswordReset.created_at, timedelta(hours=1), utcnow())
        stmt = select(func.count()).select_from(PasswordReset).where(asked)
        if user_id is not None:
            stmt = stmt.where(PasswordReset.user_id == user_id)
        if ip is not None:
            stmt = stmt.where(PasswordReset.ip == ip)
        return int(self.db.scalar(stmt) or 0)

    def _matches(self, identifier: str) -> list[User]:
        value = identifier.strip()[:254]
        if not value:
            return []
        stmt = select(User).where(User.deleted_at.is_(None), User.is_active.is_(True))
        if looks_like_email(value):
            try:
                email = normalize_email(value)
            except InvalidEmail:
                return []
            stmt = stmt.where(User.email == email)
        else:
            stmt = stmt.where(User.username == normalize_username(value)[:64])
        return [u for u in self.db.scalars(stmt.order_by(User.username)) if u.memberships]

    def request(self, identifier: str, ip: str) -> list[OutgoingMail | OutgoingNotice]:
        """Record the request and prepare the letters and the notices of the other
        channels. Commits. The caller sends them after answering, so a match does not
        take longer than a miss. One link per account, the same in every channel."""
        ip = (ip or "unknown")[:64]
        if self._count(ip=ip) >= self.settings.password_reset_per_ip:
            log.info("Password reset: limit per address reached")
            return []
        now = utcnow()
        users = self._matches(identifier)
        letters: dict[tuple[str, str], _Letter] = {}
        notices: list[OutgoingNotice] = []
        made = False
        for user in users:
            hold_account(self.db, user)
            if not user.is_active or user.deleted_at is not None:
                continue
            mail_club = self._mail_club(user) if user.email else None
            others = self.other_channels(user)
            if mail_club is None and not others:
                continue
            club_id = mail_club or next(iter(others.values()))[0]
            if self._count(user_id=user.id) >= self.settings.password_reset_per_account:
                continue
            token = self._issue(user, ip, now)
            made = True
            with acting_as(Actor(None, None, club_id, None, ip=ip)):
                record(self.db, "password_reset_requested", "user", user.id, club_id=club_id)
            if mail_club is not None and user.email:
                letter = letters.setdefault((mail_club, user.email), _Letter(mail_club, user.email))
                letter.links.append((user.username, token))
            for key, (channel_club, _channel) in others.items():
                text = self._request_text(channel_club, [(user.username, token)], ip, now)
                notices.append(OutgoingNotice(channel_club, user.id, key, text))
        if not made:
            # Counted against the address all the same: guessing logins costs the same.
            self.db.add(PasswordReset(user_id=None, token_hash=None, ip=ip, created_at=now))
        self.db.commit()
        out: list[OutgoingMail | OutgoingNotice] = [
            self._request_letter(letter, ip, now) for letter in letters.values()
        ]
        return out + notices

    def _issue(self, user: User, source: str, now: datetime) -> str:
        """A new token of the account; the links made before stop working. Not committed.
        The caller holds the account (``hold_account``), always before its reset rows: of
        two requests at the same moment only the later link works, and the address and
        the club that sends are the ones the account has now."""
        AuthService(self.db, self.settings).cancel_resets(user.id)
        token = secrets.token_urlsafe(32)
        self.db.add(
            PasswordReset(
                user_id=user.id,
                token_hash=hash_token(token),
                ip=source,
                created_at=now,
                expires_at=now + timedelta(minutes=self.settings.password_reset_minutes),
            )
        )
        return token

    # ---- a link started by an administrator -----------------------------------------------

    def route_for(self, user: User, club_id: str) -> ResetRoute:
        """How a link an administrator of ``club_id`` starts would reach the account: from
        that club when it can send, otherwise from another club of the account."""
        if user.deleted_at is not None:
            return ResetRoute(problem="admin.users.reset_link.problem.deleted")
        if not user.is_active:
            return ResetRoute(problem="admin.users.reset_link.problem.inactive")
        if not self.settings.public_url:
            return ResetRoute(problem="admin.users.reset_link.problem.no_public_url")
        mail_club = self._mail_club(user, club_id)
        others = self.other_channels(user, club_id)
        if others or (mail_club is not None and user.email):
            return ResetRoute(mail_club if user.email else None, others)
        if not user.email:
            return ResetRoute(problem="admin.users.reset_link.problem.no_address")
        return ResetRoute(problem="admin.users.reset_link.problem.no_mail")

    def send_for(self, user: User, admin_id: str, club_id: str) -> ResetSent:
        """Make a link for the account and send it now, so the administrator is told when
        it could not be sent. Commits. The caller has checked the power over the account
        and that :meth:`route_for` names no problem.

        The limits are those of the forgotten password: the account's requests are counted
        together with the person's own; the administrator's are counted per administrator,
        not per network address, or the club's own network would run out of requests. A
        link no channel took is dropped and does not count for the person; the links made
        before it stay cancelled."""
        hold_account(self.db, user)
        route = self.route_for(user, club_id)  # again: the page asked before the hold
        source = f"admin:{admin_id}"
        if (
            self._count(user_id=user.id) >= self.settings.password_reset_per_account
            or self._count(ip=source) >= self.settings.password_reset_per_ip
        ):
            self.db.rollback()
            raise ResetLimitReached()
        now = utcnow()
        token = self._issue(user, source, now)
        record(self.db, "password_reset_link", "user", user.id, club_id=club_id)
        self.db.commit()
        t = self.t
        text = "\n".join(
            [
                t.gettext("auth.reset.mail.greeting"),
                "",
                t.gettext(
                    "auth.reset.mail.by_admin",
                    club=self._club_name(club_id),
                    at=self._local_time(now, club_id),
                ),
                "",
                t.gettext("auth.reset.mail.account", username=user.username),
                self.link(token),
                "",
                t.gettext("auth.reset.mail.valid", minutes=self.settings.password_reset_minutes),
                t.gettext("auth.reset.mail.by_admin_not_you"),
            ]
        )
        messages: dict[str, OutgoingMail | OutgoingNotice] = {}
        if route.mail_club is not None and user.email:
            subject = t.gettext("auth.reset.mail.subject", club=self._club_name(route.mail_club))
            messages[EMAIL_CHANNEL] = OutgoingMail(route.mail_club, user.email, subject, text)
        for key, (channel_club, _channel) in route.others.items():
            messages[key] = OutgoingNotice(channel_club, user.id, key, text)
        result = ResetSent([], [])
        for key, message in messages.items():
            ok = deliver(self.db, self.settings, [message])
            (result.sent if ok else result.failed).append(key)
        if not result.sent:
            self._drop(token, user.id, club_id)
        return result

    def shut_after_alarm(
        self, user: User, ip: str, waiting: Sequence[tuple[str, datetime]] = ()
    ) -> AlarmLink | None:
        """«Це не я» (``app.core.auth.devices``): a link for a new password, and the old
        password stops working at once, so nobody signs in with it while the message is on
        its way. None: this installation makes no links. When no way reaches the account the
        old password stays, and ``send_after_alarm`` answers False. The caller
        holds the account, has ended its sessions, commits, and then calls
        ``send_after_alarm``. Stopped in between, the account has a password nobody knows:
        "forgot password" uses the same ways. No limit is counted against the person: the
        alarm works once. The link goes by the ways the account has after the caller put
        back what new devices changed, so never to an address or a chat such a device set.
        ``waiting``: the other new devices nobody has answered about (their kind and when
        they signed in); the message names them."""
        if not self.settings.public_url:
            return None
        self.db.flush()  # the ways to the account are the ones just put back
        now = utcnow()
        token = self._issue(user, ip[:64], now)
        t = self.t

        def text(club: str) -> str:
            lines = [
                t.gettext("auth.reset.mail.greeting"),
                "",
                t.gettext(
                    "auth.device.alarm_mail.body",
                    club=self._club_name(club),
                    at=self._local_time(now, club),
                ),
                "",
                t.gettext("auth.reset.mail.account", username=user.username),
                self.link(token),
                "",
                t.gettext("auth.reset.mail.valid", minutes=self.settings.password_reset_minutes),
            ]
            if waiting:
                lines += ["", t.gettext("auth.device.alarm_mail.waiting")]
                lines += [
                    "- "
                    + t.gettext(
                        "auth.device.waiting_item",
                        device=kind or t.gettext("auth.sessions.unknown_device"),
                        at=self._local_time(at, club),
                    )
                    for kind, at in waiting
                ]
                lines.append(t.gettext("auth.device.alarm_mail.waiting_what"))
            return "\n".join(lines)

        club_id = self._mail_club(user) or self._clubs(user)[0]
        letters = self.messages(user, "auth.reset.mail.subject", text)
        link = AlarmLink(token, club_id, user.password_hash, unknown_password_hash(), letters)
        if letters:
            record(self.db, "password_reset_link", "user", user.id, club_id=club_id)
            user.password_hash = link.shut
        return link

    def send_after_alarm(self, user: User, link: AlarmLink) -> bool:
        """Send the link of ``shut_after_alarm``, after its commit. True when some channel
        took it. Otherwise the old password works again, so that nobody is left without a
        way in, unless a new one was set meanwhile. Commits."""
        sent = [deliver(self.db, self.settings, [letter]) for letter in link.letters]
        if any(sent):
            return True
        hold_account(self.db, user)
        if user.password_hash == link.shut:
            user.password_hash = link.before
        self._drop(link.token, user.id, link.club_id)  # commits both
        return False

    def _drop(self, token: str, user_id: str, club_id: str) -> None:
        """A link that could not be sent: it stops working, and only the administrator's
        limit still counts it (a row without an account, as for a request nobody matched)."""
        self.db.execute(
            update(PasswordReset)
            .where(PasswordReset.token_hash == hash_token(token), PasswordReset.used_at.is_(None))
            .values(user_id=None, token_hash=None)
            .execution_options(synchronize_session=False)
        )
        record(self.db, "password_reset_link_failed", "user", user_id, club_id=club_id)
        self.db.commit()

    @staticmethod
    def _shown_ip(ip: str) -> str:
        """The address as written into a letter: only a real IP address, never text a
        client could have put into a forwarded header."""
        try:
            address = ipaddress.ip_address(ip)
        except ValueError:
            return "—"
        # An IPv6 scope ("fe80::1%anything") is free text as far as this check goes.
        if "%" in ip or getattr(address, "scope_id", None):
            return "—"
        return str(address)

    def _local_time(self, when: datetime, club_id: str) -> str:
        """The moment as the wall clock of the club that sends the letter reads it."""
        zone = clock.club_timezone(self.db, club_id)
        return _aware(when).astimezone(zone).strftime("%d.%m.%Y %H:%M")

    def _club_name(self, club_id: str) -> str:
        club = self.db.get(Club, club_id)
        return club.name if club else self.t.gettext("app.name")

    def _request_text(
        self, club_id: str, links: list[tuple[str, str]], ip: str, now: datetime
    ) -> str:
        t = self.t
        lines = [
            t.gettext("auth.reset.mail.greeting"),
            "",
            t.gettext(
                "auth.reset.mail.asked",
                club=self._club_name(club_id),
                at=self._local_time(now, club_id),
                ip=self._shown_ip(ip),
            ),
            "",
        ]
        for username, token in links:
            lines.append(t.gettext("auth.reset.mail.account", username=username))
            lines.append(self.link(token))
            lines.append("")
        lines += [
            t.gettext("auth.reset.mail.valid", minutes=self.settings.password_reset_minutes),
            t.gettext("auth.reset.mail.not_you"),
        ]
        return "\n".join(lines)

    def _request_letter(self, letter: _Letter, ip: str, now: datetime) -> OutgoingMail:
        return OutgoingMail(
            letter.club_id,
            letter.to,
            self.t.gettext("auth.reset.mail.subject", club=self._club_name(letter.club_id)),
            self._request_text(letter.club_id, letter.links, ip, now),
        )

    # ---- using a link -------------------------------------------------------------------

    def lookup(self, token: str) -> tuple[PasswordReset, User] | None:
        """The waiting request of a link and its account, or None when the link does not
        work (unknown, used, replaced, expired, or the account is gone)."""
        if not token or len(token) > 128:
            return None
        row = self.db.scalar(
            select(PasswordReset).where(PasswordReset.token_hash == hash_token(token))
        )
        if (
            row is None
            or row.user_id is None
            or row.used_at is not None
            or row.cancelled_at is not None
            or row.expires_at is None
            or _aware(row.expires_at) <= utcnow()
        ):
            return None
        user = self.db.get(User, row.user_id)
        if (
            user is None
            or user.deleted_at is not None
            or not user.is_active
            or not user.memberships
        ):
            return None
        return row, user

    def complete(
        self, token: str, new: str, confirm: str, ip: str
    ) -> tuple[list[str], list[OutgoingMail | OutgoingNotice]]:
        """Set the new password. Returns (error keys, confirmations): a letter to the
        account's address and a notice through every other channel that reaches it. The
        error ``auth.reset.invalid`` means the link no longer works."""
        found = self.lookup(token)
        if found is None:
            return ["auth.reset.invalid"], []
        row, user = found
        if new != confirm:
            return ["auth.password.mismatch"], []
        errors = AuthService(self.db, self.settings).check_policy(new, user)
        if errors:
            return errors, []
        hashed = hash_password(new)  # slow: before the account is held
        now = utcnow()
        hold_account(self.db, user)
        claimed = self.db.execute(
            update(PasswordReset)
            .where(
                PasswordReset.id == row.id,
                PasswordReset.used_at.is_(None),
                PasswordReset.cancelled_at.is_(None),
            )
            .values(used_at=now)
            .execution_options(synchronize_session=False)
        )
        if claimed.rowcount != 1:  # type: ignore[attr-defined]
            self.db.rollback()
            return ["auth.reset.invalid"], []
        club_id = self._mail_club(user) or self._clubs(user)[0]
        with acting_as(Actor(user.id, user.display_name, club_id, None, ip=ip)):
            user.password_hash = hashed
            user.must_change_password = False
            auth = AuthService(self.db, self.settings)
            auth.revoke_all(user.id)
            auth.cancel_resets(user.id)
            auth.clear_lockout(user.username)
            record(self.db, "password_reset_by_link", "user", user.id, club_id=club_id)
            self.db.commit()
        t = self.t
        club = self._club_name(club_id)
        text = "\n".join(
            [
                t.gettext("auth.reset.mail.greeting"),
                "",
                t.gettext(
                    "auth.reset.done_mail.body",
                    club=club,
                    username=user.username,
                    at=self._local_time(now, club_id),
                    ip=self._shown_ip(ip),
                ),
                "",
                t.gettext("auth.reset.done_mail.not_you"),
            ]
        )
        out: list[OutgoingMail | OutgoingNotice] = []
        if user.email:
            subject = t.gettext("auth.reset.done_mail.subject", club=club)
            out.append(OutgoingMail(club_id, user.email, subject, text))
        for key, (channel_club, _channel) in self.other_channels(user).items():
            out.append(OutgoingNotice(channel_club, user.id, key, text))
        return [], out


def email_letters(
    db: Session,
    settings: Settings,
    user: User,
    old: str | None,
    club_id: str,
    *,
    returned: bool = False,
) -> list[OutgoingMail]:
    """Told to both addresses when the account's address changes, or goes back after
    «Це не я» (``returned``): to ``old``, which lost the account, and to the one it has now.
    Neither letter has a link. They go from the club of the account whose mail is set up
    (as the reset letters do), which need not be ``club_id``, where the change was made."""
    svc = PasswordResetService(db, settings)
    t = svc.t
    club_id = svc._mail_club(user) or club_id
    if mailer_for(db, settings, club_id) is None:
        return []
    name = svc._club_name(club_id)
    kind = "returned_mail" if returned else "changed_mail"
    out = []
    for to, body in ((old, "body"), (user.email, "body_new")):
        if not to:
            continue
        text = "\n".join(
            [
                t.gettext("auth.reset.mail.greeting"),
                "",
                t.gettext(f"auth.email.{kind}.{body}", club=name, username=user.username),
                "",
                t.gettext("auth.email.changed_mail.not_you"),
            ]
        )
        subject = t.gettext(f"auth.email.{kind}.subject", club=name)
        out.append(OutgoingMail(club_id, to, subject, text))
    return out


def restored_letters(
    db: Session, settings: Settings, user: User, restored: Restored | None
) -> list[OutgoingMail]:
    """A reset by somebody else put the account's address back
    (``AuthService.forget_answers``): both addresses are told, as after «Це не я»."""
    if restored is None or not restored.address_back or not user.memberships:
        return []
    club_id = user.memberships[0].club_id
    return email_letters(db, settings, user, restored.was, club_id, returned=True)


def channel_linked_letter(
    db: Session, settings: Settings, user: User, channel: str
) -> OutgoingMail | None:
    """Told to the account's address when a module links another way to reach the
    account (``channel`` is its translated name, e.g. "Telegram"): reset links go there
    too from now on, so a stolen session must not add one silently. None when the
    account has no address or no club of the account can send mail."""
    if not user.email:
        return None
    svc = PasswordResetService(db, settings)
    mail_club = svc._mail_club(user)
    if mail_club is None:
        return None
    t = svc.t
    name = svc._club_name(mail_club)
    text = "\n".join(
        [
            t.gettext("auth.reset.mail.greeting"),
            "",
            t.gettext(
                "auth.channel_linked_mail.body",
                club=name,
                username=user.username,
                channel=channel,
                at=svc._local_time(utcnow(), mail_club),
            ),
            "",
            t.gettext("auth.channel_linked_mail.not_you", channel=channel),
        ]
    )
    subject = t.gettext("auth.channel_linked_mail.subject", club=name, channel=channel)
    return OutgoingMail(mail_club, user.email, subject, text)


def _send_notice(session: Session, settings: Settings, notice: OutgoingNotice) -> bool:
    channel = channel_by_key(session, settings, notice.club_id, notice.channel)
    if channel is None:
        return False
    try:
        ok = channel.send(session, settings, notice.club_id, notice.user_id, notice.text)
    except Exception:  # never let a delivery problem surface to the person
        log.exception("Password reset notice failed")
        ok = False
    if not ok:
        log.warning("Password reset notice could not be sent (%s)", notice.channel)
    return ok


def deliver(
    session: Session, settings: Settings, letters: Sequence[OutgoingMail | OutgoingNotice]
) -> bool:
    """Send prepared letters and notices now, in the caller's session; whether all of them
    were sent. Never raises."""
    all_sent = True
    for letter in letters:
        if isinstance(letter, OutgoingNotice):
            all_sent = _send_notice(session, settings, letter) and all_sent
            continue
        mailer = mailer_for(session, settings, letter.club_id)
        if mailer is None:
            all_sent = False
            continue
        try:
            ok = mailer.send(
                session, settings, letter.club_id, letter.to, letter.subject, letter.text
            )
        except Exception:  # never let a mail problem surface to the person
            log.exception("Password reset mail failed")
            ok = False
        if not ok:
            log.warning("Password reset mail could not be sent")
            all_sent = False
    return all_sent


def send_letters(letters: Sequence[OutgoingMail | OutgoingNotice], settings: Settings) -> None:
    """Send prepared letters and notices with a session of their own (runs after the
    response)."""
    if not letters:
        return
    from app.core.db import get_db

    with get_db().session() as session:
        deliver(session, settings, letters)


__all__ = [
    "EMAIL_CHANNEL",
    "RESET_PATH",
    "OutgoingMail",
    "OutgoingNotice",
    "PasswordResetService",
    "ResetLimitReached",
    "ResetRoute",
    "ResetSent",
    "channel_linked_letter",
    "deliver",
    "email_letters",
    "restored_letters",
    "send_letters",
]
