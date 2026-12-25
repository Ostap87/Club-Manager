"""Mail: privacy rules, mailboxes, messages, compose queue, shares and links.

Privacy model (applies to everyone, club admins and the super-admin included), the same
as the ``helpers`` module:

* a mailbox belongs to the user who connected it (``owner_user_id``);
* it is visible only to its owner and to users the owner shared it with
  (:class:`MailboxShare`, ``read`` or ``write``); grantees never reshare;
* anything outside the actor's visible mailboxes is "not found" (404), so ids of other
  people's mailboxes, messages and attachments cannot be probed; a visible mailbox the
  actor may not change gives 403;
* the RBAC resource ``mail`` is the ceiling: ``read`` lets a user read their own and
  shared mailboxes, ``write`` (create/update) is needed to connect a mailbox, send,
  reply and change flags. Coaches start at ``none``.

Web requests never talk to a mail server: they change the local copy and queue work for
:mod:`app.modules.mail.sync` (a background worker, and the ``mail.sync`` job).
"""

from __future__ import annotations

import mimetypes
import re
from collections.abc import Callable, Collection, Iterable, Mapping, Sequence
from contextlib import suppress
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from email.utils import make_msgid
from functools import wraps
from typing import Any, Concatenate

from sqlalchemy import ColumnElement, Select, and_, delete, func, or_, select, update
from sqlalchemy.exc import InvalidRequestError
from sqlalchemy.orm import Session

from app.core import mail_errors
from app.core.audit.service import record
from app.core.clock import club_timezone
from app.core.config import Settings
from app.core.context import ClubContext
from app.core.db import read_once, utcnow
from app.core.errors import ValidationFailed
from app.core.models import Role, User, UserClub, UserSession
from app.core.rbac.admin_rights import kept_hidden, visible_users
from app.core.rbac.service import PermissionDenied, PermissionService
from app.core.storage import Storage, current_storage, delete_after_commit, new_key, put_for_row
from app.core.storage.names import clean_name, document_name
from app.core.tenancy import NotFound
from app.modules.athletes.domain import normalize_email
from app.modules.athletes.models import Athlete
from app.modules.athletes.service import CONTACTS, CORE, AthleteRepository
from app.modules.mail import crypto
from app.modules.mail.models import (
    BodyState,
    FolderRole,
    MailAttachment,
    Mailbox,
    MailboxShare,
    MailboxStatus,
    MailFolder,
    MailLink,
    MailMessage,
    MailOutbox,
    OutboxStatus,
    ShareLevel,
)
from app.modules.mail.presets import PRESETS, SECURITY
from app.modules.mail.settings import mail_env
from app.modules.mail.sync import ACCOUNT, STALE_SENDING, lock_mailbox, storage_ext

RESOURCE = "mail"
MODULE = "mail"
OWNER = "owner"
LEVELS = tuple(lv.value for lv in ShareLevel)
PAGE_SIZE = 50
MAX_RECIPIENTS = 100
HOST_RE = re.compile(r"^[A-Za-z0-9.-]{1,253}$")
ROLE_ORDER = {r.value: i for i, r in enumerate(FolderRole)}
MOVE_TARGETS = (FolderRole.INBOX.value, FolderRole.ARCHIVE.value, FolderRole.TRASH.value)
# Google app passwords are 16 characters (shown as four groups of four).
GMAIL_APP_PASSWORD_LENGTH = 16
# How long a letter the server accepted stays in the outbox list.
SENT_SHOWN = timedelta(hours=24)
# Letters that wait for a person: they never go by themselves.
BY_HAND = (OutboxStatus.ERROR.value, OutboxStatus.PAUSED.value)
UNSENT = (OutboxStatus.QUEUED.value, *BY_HAND)
HELD = (MailboxStatus.AUTH.value, MailboxStatus.PASSWORD.value)


@dataclass(frozen=True)
class OutboxView:
    """What the outbox row says about a letter: its state, why it waits or failed, and
    whether the program sends it by itself (codes and keys only, never server text)."""

    state: str  # queued | accepted | error | paused
    sending: bool
    to: list[str]
    problem: mail_errors.MailProblem | None
    held_by_mailbox: bool
    auto_retry: bool
    next_attempt_at: datetime | None
    reason_key: str | None  # mail.outbox.held_* when the mailbox holds it

    @property
    def category(self) -> str | None:
        return self.problem.category if self.problem else None

    @property
    def hint_key(self) -> str | None:
        return f"mail_error.hint.{self.problem.category}" if self.problem else None


@dataclass(frozen=True)
class UnsentLetters:
    """The unsent letters of a mailbox, and what saving a new password does to them."""

    go: int  # sent by themselves once the login works
    stay: int  # only by a click
    paused: int  # of those: paused by a change of the settings
    ids: tuple[str, ...]

    @property
    def total(self) -> int:
        return self.go + self.stay


def _about_login(code: str | None) -> bool:
    problem = mail_errors.classify(code)
    return problem is not None and (
        problem.category.startswith("auth") or problem.category == "password"
    )


def goes_after_login_fix(status: str) -> bool:
    """Whether a new password lets this letter go by itself: only one that waits in the
    queue. The page says of a failed letter that it will not be sent by itself, whatever
    stopped it (an older version put a refused login there too)."""
    return status == OutboxStatus.QUEUED.value


def _is_unsent(mailbox_id: str) -> ColumnElement[bool]:
    """The letters of a mailbox that exist only here and that nobody is sending now. One
    left "being sent" by a program that stopped is among them (``sync.send_outbox``)."""
    return and_(
        MailOutbox.mailbox_id == mailbox_id,
        or_(
            MailOutbox.status.in_(UNSENT),
            and_(
                MailOutbox.status == OutboxStatus.SENDING.value,
                MailOutbox.updated_at < utcnow() - STALE_SENDING,
            ),
        ),
    )


def _gives_back[**P, R](
    method: Callable[Concatenate[MailService, P], R],
) -> Callable[Concatenate[MailService, P], R]:
    """For whatever takes ``MailService._lock``: a refusal rolls back at once, and with it
    goes the lock. The end of the request is too late: it needs a free moment of the event
    loop, and there a form may be waiting for this very lock."""

    @wraps(method)
    def call(self: MailService, /, *args: P.args, **kwargs: P.kwargs) -> R:
        try:
            return method(self, *args, **kwargs)
        except BaseException:
            who = [o for o in self.session.identity_map.values() if type(o) in (User, UserSession)]
            self.session.rollback()
            # The rollback forgets who asks, and the page of the refusal, drawn when the
            # session is closed already, says it.
            for one in who:
                with suppress(InvalidRequestError):
                    self.session.refresh(one)
            raise

    return call


class LetterGone(Exception):
    """The letter opened to be written anew was sent, queued or replaced meanwhile."""


def broken_mailboxes(session: Session, club_id: str, user_id: str) -> list[str]:
    """``core.broken_mailboxes``: the user's own connected mailboxes that cannot connect."""
    return list(
        session.scalars(
            select(Mailbox.address).where(
                Mailbox.club_id == club_id,
                Mailbox.owner_user_id == user_id,
                Mailbox.deleted_at.is_(None),
                Mailbox.status.in_(
                    (
                        MailboxStatus.AUTH.value,
                        MailboxStatus.PASSWORD.value,
                        MailboxStatus.ERROR.value,
                    )
                ),
            )
        )
    )


def mailbox_problem(mb: Mailbox) -> mail_errors.MailProblem | None:
    if mb.status == MailboxStatus.PASSWORD.value:
        return mail_errors.classify("password")
    if mb.status == MailboxStatus.AUTH.value:
        parts = mail_errors.parse_test(mb.test_result)
        stage = next((s for s in ("imap", "smtp") if (parts.get(s) or "").startswith("auth")), None)
        return mail_errors.classify(mb.last_error or "auth", stage)
    if mb.status == MailboxStatus.ERROR.value:
        return mail_errors.classify(mb.last_error or "network")
    if mb.test_status == "error":
        smtp = mail_errors.parse_test(mb.test_result)["smtp"]
        if smtp and smtp != "ok":
            return mail_errors.classify(smtp, "smtp")
    return None


def outbox_view(o: MailOutbox, mb: Mailbox) -> OutboxView:
    """The state of a queued letter, and the reason, in this order: a failed letter's own
    error; a mailbox that cannot log in holds it; its own temporary error (next attempt
    by itself); the mailbox's connection error."""
    to = list(o.to_addrs or [])
    if o.status == OutboxStatus.SENT.value:
        return OutboxView("accepted", False, to, None, False, False, None, None)
    if o.status == OutboxStatus.ERROR.value:
        problem = mail_errors.classify(o.last_error or "server")
        return OutboxView("error", False, to, problem, False, False, None, None)
    if o.status == OutboxStatus.PAUSED.value:
        problem = mail_errors.classify(o.last_error)
        return OutboxView("paused", False, to, problem, False, False, None, None)
    sending = o.status == OutboxStatus.SENDING.value
    if mb.status in HELD:
        own = mail_errors.classify(o.last_error)
        problem = own if own and own.category.startswith("auth") else mailbox_problem(mb)
        key = "held_password" if mb.status == MailboxStatus.PASSWORD.value else "held_auth"
        return OutboxView("queued", sending, to, problem, True, True, None, f"mail.outbox.{key}")
    if o.last_error:
        problem = mail_errors.classify(o.last_error)
        return OutboxView("queued", sending, to, problem, False, True, o.next_attempt_at, None)
    if mb.status == MailboxStatus.ERROR.value:
        problem = mailbox_problem(mb)
        return OutboxView(
            "queued", sending, to, problem, False, True, None, "mail.outbox.held_network"
        )
    return OutboxView("queued", sending, to, None, False, True, None, None)


def _text(raw: Any, limit: int) -> str:
    return str(raw or "").strip()[:limit]


def _bool(raw: Any) -> bool:
    if isinstance(raw, bool):
        return raw
    return str(raw or "").strip().lower() in ("1", "true", "on", "yes")


def _needle(q: str) -> str:
    return " ".join(q.casefold().split())


def _subject(raw: Mapping[str, Any]) -> str:
    return " ".join(_text(raw.get("subject"), 998).split())  # no line breaks


def split_addresses(raw: Any) -> list[str]:
    """``"a@x.ua, B <b@y.com>; c@z"`` or a list -> normalized addresses; ValueError."""
    from email.utils import getaddresses

    items = raw if isinstance(raw, list | tuple) else [str(raw or "")]
    out: list[str] = []
    for _name, addr in getaddresses([str(i).replace(";", ",") for i in items]):
        addr = addr.strip()
        if not addr:
            continue
        email = normalize_email(addr)  # raises ValueError
        if email and email not in out:
            out.append(email)
    return out


@dataclass(frozen=True)
class VisibleLink:
    id: str
    entity_type: str
    entity_id: str
    label: str
    href: str
    source: str


@dataclass(frozen=True)
class Upload:
    filename: str
    content_type: str
    data: bytes


class MailService:
    def __init__(self, session: Session, ctx: ClubContext, settings: Settings) -> None:
        self.session = session
        self.ctx = ctx
        self.settings = settings
        self.perms = PermissionService(session, ctx.actor)
        self._levels: dict[str, str] | None = None

    # ---- access ------------------------------------------------------------------------

    def require_module(self) -> None:
        self.perms.require(f"{RESOURCE}.read")

    @property
    def me(self) -> str:
        if not self.ctx.actor.user_id:
            raise PermissionDenied(f"{RESOURCE}.read")
        return self.ctx.actor.user_id

    @property
    def module_write(self) -> bool:
        return self.perms.can(f"{RESOURCE}.update")

    def levels(self) -> dict[str, str]:
        """mailbox id -> the actor's access (``owner`` / ``write`` / ``read``)."""
        if self._levels is None:
            key = ("mail.levels", self.ctx.club_id, self.me)
            self._levels = dict(read_once(self.session, key, self._read_levels))
        return self._levels

    def _read_levels(self) -> dict[str, str]:
        levels: dict[str, str] = {}
        own = self.session.scalars(
            select(Mailbox.id).where(
                Mailbox.club_id == self.ctx.club_id,
                Mailbox.owner_user_id == self.me,
                Mailbox.deleted_at.is_(None),
            )
        )
        for mid in own:
            levels[mid] = OWNER
        shared = self.session.execute(
            select(MailboxShare.mailbox_id, MailboxShare.level)
            .join(Mailbox, Mailbox.id == MailboxShare.mailbox_id)
            .where(
                MailboxShare.club_id == self.ctx.club_id,
                MailboxShare.grantee_user_id == self.me,
                MailboxShare.deleted_at.is_(None),
                Mailbox.deleted_at.is_(None),
                Mailbox.owner_user_id != self.me,
            )
        )
        for mid, level in shared:
            levels.setdefault(mid, level)
        return levels

    def access(self, mailbox_id: str) -> str | None:
        return self.levels().get(mailbox_id)

    def can_write(self, mailbox_id: str) -> bool:
        return self.module_write and self.access(mailbox_id) in (OWNER, ShareLevel.WRITE.value)

    def require_write(self, mailbox_id: str) -> None:
        level = self.access(mailbox_id)
        if level is None:
            raise NotFound(f"Mailbox {mailbox_id}")
        if not self.can_write(mailbox_id):
            raise PermissionDenied(f"{RESOURCE}.update")

    def require_owner(self, mailbox_id: str) -> None:
        level = self.access(mailbox_id)
        if level is None:
            raise NotFound(f"Mailbox {mailbox_id}")
        if level != OWNER:
            raise PermissionDenied(f"{RESOURCE}.update")

    def require_owner_write(self, mailbox_id: str) -> None:
        """The owner changes his mailbox (its settings, the check, who may see it) only
        with "write" on the module: at "read" he reads it, nothing more."""
        self.require_owner(mailbox_id)
        if not self.module_write:
            raise PermissionDenied(f"{RESOURCE}.update")

    # ---- mailboxes ----------------------------------------------------------------------

    def mailboxes(self) -> list[Mailbox]:
        ids = list(self.levels())
        if not ids:
            return []
        rows = read_once(
            self.session,
            ("mail.mailboxes", *ids),
            lambda: list(self.session.scalars(select(Mailbox).where(Mailbox.id.in_(ids)))),
        )
        return sorted(rows, key=lambda m: (self.access(m.id) != OWNER, m.display_name.casefold()))

    def mailbox(self, mailbox_id: str) -> Mailbox:
        if self.access(mailbox_id) is None:
            raise NotFound(f"Mailbox {mailbox_id}")
        mb = self.session.get(Mailbox, mailbox_id)
        if mb is None or mb.deleted_at is not None or mb.club_id != self.ctx.club_id:
            raise NotFound(f"Mailbox {mailbox_id}")
        return mb

    def _lock(self, mailbox_id: str) -> Mailbox:
        """``sync.lock_mailbox``: before anything is decided about its letters. Only in a
        method that ``_gives_back`` the lock when it refuses."""
        mb = lock_mailbox(self.session, mailbox_id)
        if mb is None:
            raise NotFound(f"Mailbox {mailbox_id}")
        return mb

    def owner_names(self, boxes: Iterable[Mailbox]) -> dict[str, str]:
        ids = {b.owner_user_id for b in boxes}
        if not ids:
            return {}
        rows = self.session.execute(select(User.id, User.display_name).where(User.id.in_(ids)))
        return {uid: name for uid, name in rows}

    def clean_mailbox(
        self, raw: Mapping[str, Any], *, current: Mailbox | None = None
    ) -> dict[str, Any]:
        errors: dict[str, str] = {}
        values: dict[str, Any] = {}
        provider = _text(raw.get("provider"), 16) or (current.provider if current else "other")
        if provider not in PRESETS:
            errors["provider"] = "mail.error.provider"
            provider = "other"
        preset = PRESETS[provider]
        values["provider"] = provider
        try:
            address = normalize_email(_text(raw.get("address"), 254))
        except ValueError:
            address = None
            errors["address"] = "mail.error.address"
        if not address and "address" not in errors:
            errors["address"] = "mail.error.address"
        values["address"] = address
        values["display_name"] = _text(raw.get("display_name"), 200) or (address or "")
        values["username"] = _text(raw.get("username"), 254) or (address or "")
        for proto in ("imap", "smtp"):
            host = _text(raw.get(f"{proto}_host"), 253) or getattr(preset, f"{proto}_host")
            if not host or not HOST_RE.match(host):
                errors[f"{proto}_host"] = "mail.error.host"
            values[f"{proto}_host"] = host
            try:
                port = int(raw.get(f"{proto}_port") or getattr(preset, f"{proto}_port"))
                if not 1 <= port <= 65535:
                    raise ValueError
            except (TypeError, ValueError):
                errors[f"{proto}_port"] = "mail.error.port"
                port = 0
            values[f"{proto}_port"] = port
            security = _text(raw.get(f"{proto}_security"), 16) or getattr(
                preset, f"{proto}_security"
            )
            if security not in SECURITY:
                errors[f"{proto}_security"] = "mail.error.security"
            values[f"{proto}_security"] = security
        values["signature"] = _text(raw.get("signature"), 2000) or None
        if "append_sent" in raw:
            values["append_sent"] = _bool(raw.get("append_sent"))
        elif current is None:
            values["append_sent"] = not preset.saves_sent
        password = str(raw.get("password") or "")
        if password and provider == "gmail":
            # Google shows an app password in groups of four: the spaces are not part of it.
            # It is always 16 characters, so anything else is the normal account password
            # or a typo, which Gmail would only refuse later, after the save.
            password = "".join(password.split())
            if len(password) != GMAIL_APP_PASSWORD_LENGTH:
                errors["password"] = "mail.error.gmail_app_password"  # noqa: S105 - i18n key
        if password:
            if len(password) > 512:
                errors["password"] = "mail.error.password"  # noqa: S105 - i18n key
            values["password_blob"] = crypto.seal(password, self.settings.resolved_secret_key())
        elif current is None or current.password_blob is None:
            errors["password"] = "mail.error.password"  # noqa: S105 - i18n key
        if errors:
            raise ValidationFailed(errors)
        return values

    def connect(self, raw: Mapping[str, Any]) -> Mailbox:
        self.perms.require(f"{RESOURCE}.create")
        values = self.clean_mailbox(raw)
        mb = Mailbox(club_id=self.ctx.club_id, owner_user_id=self.me, **values)
        mb.status = MailboxStatus.NEW.value
        mb.test_status = "requested"
        mb.test_requested_at = utcnow()
        self.session.add(mb)
        self.session.flush()
        self._levels = None
        record(self.session, "mail_connected", "mailbox", mb.id, summary=mb.provider)
        return mb

    @_gives_back
    def update_mailbox(self, mb: Mailbox, raw: Mapping[str, Any]) -> Mailbox:
        self.require_owner_write(mb.id)
        self._lock(mb.id)
        values = self.clean_mailbox(raw, current=mb)
        server_changed = any(
            values.get(k) != getattr(mb, k)
            for k in ("imap_host", "imap_port", "imap_security", "username")
        )
        account_changed = any(values.get(k) != getattr(mb, k) for k in ACCOUNT)
        changed = sorted(
            k for k, v in values.items() if k != "password_blob" and v != getattr(mb, k)
        ) + (["password"] if "password_blob" in values else [])
        for k, v in values.items():
            setattr(mb, k, v)
        if "password_blob" in values or server_changed:
            mb.status = MailboxStatus.NEW.value if server_changed else MailboxStatus.OK.value
            mb.last_error = None
            mb.attempts = 0
            mb.next_sync_at = None
        if account_changed:
            self._pause_letters(mb)
        elif "password_blob" in values:
            self._requeue_after_login_fix(mb)
        if server_changed:
            # Another account or server: the cached copy no longer matches.
            mb.last_sync_at = None
            self._drop_cache(mb)
        self.request_test(mb)
        if changed:
            record(
                self.session,
                "mail_settings_changed",
                "mailbox",
                mb.id,
                changes={"fields": changed},
            )
        return mb

    def _requeue_after_login_fix(self, mb: Mailbox) -> None:
        """A new password: the letters it lets go (``goes_after_login_fix``) go back to the
        queue without the old reason (it no longer applies), sent once the password works."""
        rows = self.session.execute(
            select(MailOutbox.id, MailOutbox.status, MailOutbox.last_error).where(
                MailOutbox.mailbox_id == mb.id,
                MailOutbox.status.in_(UNSENT),
                MailOutbox.last_error.is_not(None),
            )
        ).all()
        for oid, status, code in rows:
            if not (_about_login(code) and goes_after_login_fix(status)):
                continue
            # Only as it was read: a worker may have taken it meanwhile.
            self.session.execute(
                update(MailOutbox)
                .where(MailOutbox.id == oid, MailOutbox.status == status)
                .values(
                    status=OutboxStatus.QUEUED.value,
                    attempts=0,
                    next_attempt_at=None,
                    last_error=None,
                )
            )

    def _pause_letters(self, mb: Mailbox) -> None:
        """Another account or server: the unsent letters exist only here, so they stay with
        their files, but none of them leaves from the new account until somebody says so.
        A letter being sent right now is left to its worker (``sync.send_outbox``). The
        reason of a failure is kept while it still says something about the letter."""
        self.session.flush()
        of_mailbox = MailOutbox.mailbox_id == mb.id
        paused = {
            "status": OutboxStatus.PAUSED.value,
            "attempts": 0,
            "next_attempt_at": None,
            "updated_at": utcnow(),
        }
        self.session.execute(
            update(MailOutbox)
            .where(of_mailbox, MailOutbox.status == OutboxStatus.QUEUED.value)
            .values(**paused, last_error=None)
        )
        failed = self.session.execute(
            select(MailOutbox.id, MailOutbox.last_error).where(
                of_mailbox, MailOutbox.status == OutboxStatus.ERROR.value
            )
        ).all()
        for oid, code in failed:
            problem = mail_errors.classify(code)
            stale = _about_login(code) or (problem is not None and problem.transient)
            self.session.execute(
                update(MailOutbox)
                .where(MailOutbox.id == oid, MailOutbox.status == OutboxStatus.ERROR.value)
                .values(**paused, last_error=None if stale else code)
            )

    def unsent_letters(self, mb: Mailbox) -> UnsentLetters:
        rows = self.session.execute(
            select(MailOutbox.id, MailOutbox.status)
            .where(_is_unsent(mb.id))
            .order_by(MailOutbox.created_at, MailOutbox.id)
        ).all()
        go = sum(goes_after_login_fix(status) for _id, status in rows)
        paused = sum(status == OutboxStatus.PAUSED.value for _id, status in rows)
        return UnsentLetters(go, len(rows) - go, paused, tuple(i for i, _status in rows))

    @_gives_back
    def disconnect(self, mb: Mailbox, *, shown: Collection[str] = ()) -> None:
        """``shown``: the unsent letters (their ids) the person was told would be lost with
        the mailbox. Refused when there is another one, or when one is being sent."""
        self.require_owner_write(mb.id)
        self._lock(mb.id)
        letters = self.session.scalars(select(MailOutbox).where(_is_unsent(mb.id))).all()
        going = select(MailOutbox.id).where(
            MailOutbox.mailbox_id == mb.id,
            MailOutbox.status == OutboxStatus.SENDING.value,
            MailOutbox.id.not_in([o.id for o in letters]),
        )
        if self.session.scalar(going.limit(1)):
            raise ValidationFailed({"mailbox": "mail.error.disconnect_sending"})
        if any(o.id not in shown for o in letters):
            raise ValidationFailed({"mailbox": "mail.error.disconnect_unsent"})
        self._drop_cache(mb)
        self._drop_letters(letters)
        for s in self.session.scalars(select(MailboxShare).where(MailboxShare.mailbox_id == mb.id)):
            s.deleted_at = s.deleted_at or utcnow()
        mb.password_blob = None
        mb.deleted_at = utcnow()
        mb.deleted_by = self.me
        self.session.flush()
        self._levels = None
        record(self.session, "mail_disconnected", "mailbox", mb.id)

    def _drop_cache(self, mb: Mailbox) -> None:
        """What the mail server has too: folders, letters and their downloaded files. The
        unsent letters are no cache (``_pause_letters``)."""
        storage_keys = self.session.scalars(
            select(MailAttachment.storage_key)
            .join(MailMessage, MailMessage.id == MailAttachment.message_id)
            .where(MailMessage.mailbox_id == mb.id, MailAttachment.storage_key.is_not(None))
        )
        # The cached files go once the dropped cache is committed (app.core.storage).
        delete_after_commit(self.session, current_storage(), list(storage_keys))
        for model in (MailMessage, MailFolder):
            for row in self.session.scalars(select(model).where(model.mailbox_id == mb.id)):
                self.session.delete(row)

    def _drop_letters(self, letters: Iterable[MailOutbox]) -> None:
        for row in letters:
            own = [str(a["key"]) for a in row.attachments or [] if a.get("own") and a.get("key")]
            delete_after_commit(self.session, current_storage(), own)
            self.session.delete(row)

    def request_test(self, mb: Mailbox) -> None:
        self.require_owner_write(mb.id)
        mb.test_status = "requested"
        mb.test_result = None
        mb.test_requested_at = utcnow()
        self.session.flush()

    # ---- folders and messages -------------------------------------------------------------

    def folders(self, mb: Mailbox) -> list[MailFolder]:
        rows = self.session.scalars(select(MailFolder).where(MailFolder.mailbox_id == mb.id))
        return sorted(rows, key=lambda f: (ROLE_ORDER.get(f.role, 99), f.name.casefold()))

    def folder(self, mb: Mailbox, folder_id: str | None) -> MailFolder | None:
        folders = self.folders(mb)
        if folder_id:
            for f in folders:
                if f.id == folder_id:
                    return f
            raise NotFound(f"MailFolder {folder_id}")
        return next((f for f in folders if f.role == FolderRole.INBOX.value), None) or (
            folders[0] if folders else None
        )

    def _visible_messages(self) -> Select[MailMessage]:
        return select(MailMessage).where(
            MailMessage.club_id == self.ctx.club_id,
            MailMessage.mailbox_id.in_(list(self.levels()) or [""]),
            MailMessage.removed.is_(False),
        )

    def messages(
        self,
        mb: Mailbox,
        folder: MailFolder | None,
        *,
        q: str = "",
        unread: bool = False,
        flagged: bool = False,
        offset: int = 0,
        limit: int = PAGE_SIZE,
        keep: str = "",
    ) -> tuple[list[MailMessage], bool]:
        """A page of messages, newest first; ``q`` searches the whole mailbox. ``keep``: a
        letter that stays in its place though it no longer fits ``unread`` / ``flagged``
        (it has just been read, or its mark taken off)."""
        stmt = self._listed(mb, folder, q=q, unread=unread, flagged=flagged, keep=keep)
        stmt = stmt.order_by(MailMessage.sent_at.desc().nulls_last(), MailMessage.uid.desc())
        needle = _needle(q)
        if needle:
            # SQLite lower() is ASCII-only: filter casefolded text in Python, loading only
            # the search column (bodies can be megabytes each).
            ids = [
                mid
                for mid, text in self.session.execute(
                    stmt.with_only_columns(MailMessage.id, MailMessage.search_text)
                )
                if needle in (text or "")
            ][offset : offset + limit + 1]
            found = {
                m.id: m
                for m in self.session.scalars(select(MailMessage).where(MailMessage.id.in_(ids)))
            }
            page = [found[i] for i in ids if i in found]
        else:
            page = list(self.session.scalars(stmt.offset(offset).limit(limit + 1)))
        return page[:limit], len(page) > limit

    def _listed(
        self,
        mb: Mailbox,
        folder: MailFolder | None,
        *,
        q: str,
        unread: bool,
        flagged: bool,
        keep: str = "",
    ) -> Select[MailMessage]:
        """The letters of a list, but for the words of ``q``."""
        stmt = self._visible_messages().where(MailMessage.mailbox_id == mb.id)
        if folder is not None and not q.strip():
            stmt = stmt.where(MailMessage.folder_id == folder.id)
        if unread:
            stmt = stmt.where(MailMessage.seen.is_(False) | (MailMessage.id == keep))
        if flagged:
            stmt = stmt.where(MailMessage.flagged.is_(True) | (MailMessage.id == keep))
        return stmt

    def count(
        self,
        mb: Mailbox,
        folder: MailFolder | None,
        *,
        q: str = "",
        unread: bool = False,
        flagged: bool = False,
    ) -> int:
        """How many letters the whole list of ``messages`` has."""
        stmt = self._listed(mb, folder, q=q, unread=unread, flagged=flagged)
        needle = _needle(q)
        if needle:
            texts = self.session.scalars(stmt.with_only_columns(MailMessage.search_text))
            return sum(needle in (text or "") for text in texts)
        return self.session.scalar(stmt.with_only_columns(func.count(MailMessage.id))) or 0

    def message(self, message_id: str) -> MailMessage:
        msg = self.session.scalar(self._visible_messages().where(MailMessage.id == message_id))
        if msg is None:
            raise NotFound(f"MailMessage {message_id}")
        return msg

    def thread(self, msg: MailMessage) -> list[MailMessage]:
        if not msg.thread_key:
            return [msg]
        rows = self.session.scalars(
            self._visible_messages()
            .where(
                MailMessage.mailbox_id == msg.mailbox_id, MailMessage.thread_key == msg.thread_key
            )
            .order_by(MailMessage.sent_at.nulls_first())
        )
        return list(rows) or [msg]

    def attachments(self, msg: MailMessage) -> list[MailAttachment]:
        return list(
            self.session.scalars(
                select(MailAttachment)
                .where(MailAttachment.message_id == msg.id)
                .order_by(MailAttachment.part_index)
            )
        )

    def attachment(self, attachment_id: str) -> tuple[MailAttachment, MailMessage]:
        att = self.session.get(MailAttachment, attachment_id)
        if att is None:
            raise NotFound(f"MailAttachment {attachment_id}")
        return att, self.message(att.message_id)

    def unread_total(self) -> int:
        ids = list(self.levels())
        if not ids:
            return 0
        return int(
            self.session.scalar(
                select(func.coalesce(func.sum(MailFolder.unread), 0)).where(
                    MailFolder.mailbox_id.in_(ids), MailFolder.role == FolderRole.INBOX.value
                )
            )
            or 0
        )

    def request_body(self, msg: MailMessage) -> bool:
        """True when the body must be downloaded first (the caller kicks the worker)."""
        if msg.body_state in (BodyState.NONE.value, BodyState.ERROR.value):
            msg.body_state = BodyState.REQUESTED.value
            self.session.flush()
        return msg.body_state == BodyState.REQUESTED.value

    def request_attachment(self, att: MailAttachment) -> None:
        if att.storage_key is None and not att.requested:
            att.requested = True
            self.session.flush()

    # ---- actions on messages ----------------------------------------------------------------

    def _pending(self, msg: MailMessage, **changes: object) -> None:
        pending = dict(msg.pending or {})
        pending.update(changes)
        msg.pending = pending

    def mark(
        self, msg: MailMessage, *, seen: bool | None = None, flagged: bool | None = None
    ) -> None:
        self.require_write(msg.mailbox_id)
        delta = 0
        if seen is not None and seen != msg.seen:
            msg.seen = seen
            self._pending(msg, seen=seen)
            delta = -1 if seen else 1
        if flagged is not None and flagged != msg.flagged:
            msg.flagged = flagged
            self._pending(msg, flagged=flagged)
        if delta:
            folder = self.session.get(MailFolder, msg.folder_id)
            if folder is not None:
                folder.unread = max(0, folder.unread + delta)
        self.session.flush()

    def mark_seen_on_open(self, msg: MailMessage) -> None:
        """Opening a message marks it read for users who may change the mailbox."""
        if not msg.seen and self.can_write(msg.mailbox_id):
            self.mark(msg, seen=True)

    def move(self, msg: MailMessage, target: str) -> MailMessage:
        self.require_write(msg.mailbox_id)
        if target not in MOVE_TARGETS:
            raise ValidationFailed({"target": "mail.error.target"})
        mb = self.mailbox(msg.mailbox_id)
        dest = next((f for f in self.folders(mb) if f.role == target), None)
        if dest is None:
            raise ValidationFailed({"target": "mail.error.no_folder"})
        if dest.id == msg.folder_id:
            return msg
        source = self.session.get(MailFolder, msg.folder_id)
        if source is not None and not msg.seen:
            source.unread = max(0, source.unread - 1)
        if source is not None:
            source.total = max(0, source.total - 1)
        msg.removed = True
        self._pending(msg, move=target)
        self.session.flush()
        if target == FolderRole.TRASH.value:
            record(self.session, "mail_deleted", "mailbox", mb.id, changes={"count": 1})
        return msg

    # ---- compose --------------------------------------------------------------------------

    def compose_defaults(
        self, mb: Mailbox, *, source: MailMessage | None, mode: str, to: str = ""
    ) -> dict[str, Any]:
        """Prefilled fields for new / reply / reply_all / forward."""
        out: dict[str, Any] = {"to": to, "cc": "", "subject": "", "body": "", "mode": mode}
        signature = f"\n\n-- \n{mb.signature}" if mb.signature else ""
        if source is None:
            out["body"] = signature
            out["mode"] = "new"
            return out
        subject = source.subject or ""
        quoted = "\n".join(
            f"> {ln}" for ln in (source.text_body or source.snippet or "").splitlines()
        )
        when = ""
        if source.sent_at is not None:
            sent_at = (
                source.sent_at if source.sent_at.tzinfo else source.sent_at.replace(tzinfo=UTC)
            )
            zone = club_timezone(self.session, self.ctx.club_id)  # as the club reads the clock
            when = sent_at.astimezone(zone).strftime("%d.%m.%Y %H:%M")
        sender = source.from_addr or ""
        if mode == "forward":
            out["subject"] = (
                subject if subject.lower().startswith(("fwd:", "fw:")) else f"Fwd: {subject}"
            )
            out["body"] = (
                f"{signature}\n\n---------- Forwarded message ----------\n"
                f"From: {sender}\nDate: {when}\nSubject: {subject}\n\n{source.text_body or ''}"
            )
            return out
        out["subject"] = subject if subject.lower().startswith("re:") else f"Re: {subject}"
        out["to"] = source.reply_to or sender
        if mode == "reply_all":
            me = {mb.address.lower(), (out["to"] or "").lower()}
            cc = [a for _n, a in (source.to_addrs or []) + (source.cc_addrs or []) if a not in me]
            out["cc"] = ", ".join(dict.fromkeys(cc))
        out["body"] = f"{signature}\n\n{when}, {sender}:\n{quoted}"
        return out

    @_gives_back
    def queue_send(
        self,
        mb: Mailbox,
        raw: Mapping[str, Any],
        uploads: Sequence[Upload],
        storage: Storage,
        *,
        source: MailMessage | None = None,
        athlete_files: Sequence[tuple[str, str, int]] = (),
        replaces: MailOutbox | None = None,
        kept: Sequence[int] = (),
        sender: str | None = None,
    ) -> MailOutbox:
        """Validate and queue a message; the worker sends it. ``replaces``: the unsent
        letter it was made from, which goes; ``kept``: which of its uploads move over.
        ``sender``: the address the person saw; refused when the mailbox has another."""
        self.require_write(mb.id)
        errors: dict[str, str] = {}
        recipients: dict[str, list[str]] = {}
        for field in ("to", "cc", "bcc"):
            try:
                recipients[field] = split_addresses(raw.get(field))
            except ValueError:
                errors[field] = "mail.error.recipients"
                recipients[field] = []
        total = sum(len(v) for v in recipients.values())
        if not recipients["to"] and "to" not in errors:
            errors["to"] = "mail.error.no_recipients"
        if total > MAX_RECIPIENTS:
            errors["to"] = "mail.error.too_many_recipients"
        subject = _subject(raw)
        body = str(raw.get("body") or "")
        limit = mail_env().max_send_mb * 1024 * 1024
        size = len(body.encode()) + sum(len(u.data) for u in uploads)
        size += sum(int(sz) for _k, _n, sz in athlete_files)
        if replaces is not None:
            old_files = replaces.attachments or []
            size += sum(int(str(a.get("size") or 0)) for i, a in enumerate(old_files) if i in kept)
        if size > limit:
            errors["attachments"] = "mail.error.too_large"
        mode = _text(raw.get("mode"), 16) or "new"
        if mode not in ("new", "reply", "reply_all", "forward"):
            mode = "new"
        if errors:
            raise ValidationFailed(errors)
        if source is not None and source.mailbox_id != mb.id:
            # Quoting a message of another mailbox is fine, changing that mailbox is not:
            # the original is not marked as answered.
            source = None
        sender = sender if sender is not None else mb.address
        # Two mailboxes always in the same order: nobody waits for whoever waits for him.
        for mailbox_id in sorted({mb.id, replaces.mailbox_id if replaces is not None else mb.id}):
            self._lock(mailbox_id)
        if mb.address != sender:
            raise ValidationFailed({"mailbox_id": "mail.error.sender_changed"})
        files = self._take_over(replaces, kept) if replaces is not None else []
        for up in uploads:
            key = new_key(self.ctx.club_id, "mail", storage_ext(up.filename))
            put_for_row(self.session, storage, key, up.data)
            files.append(
                {
                    "name": clean_name(up.filename),
                    "key": key,
                    "type": up.content_type[:127] or "application/octet-stream",
                    "size": len(up.data),
                    "own": True,
                }
            )
        for key, name, sz in athlete_files:
            kind = mimetypes.guess_type(key)[0] or ""
            files.append({"name": name, "key": key, "type": kind, "size": int(sz), "own": False})
        refs = None
        in_reply_to = None
        if source is not None and mode in ("reply", "reply_all"):
            in_reply_to = source.message_id
            refs = " ".join(
                p for p in ((source.refs or ""), (source.message_id or "")) if p
            ).strip()
        elif replaces is not None:  # the same answer: its thread is known from the letter
            mode, in_reply_to, refs = replaces.kind, replaces.in_reply_to, replaces.refs
        answered = source.id if source is not None else None
        if answered is None and replaces is not None and replaces.mailbox_id == mb.id:
            answered = replaces.source_message_id
        domain = mb.address.split("@", 1)[-1] or "localhost"
        out = MailOutbox(
            club_id=self.ctx.club_id,
            mailbox_id=mb.id,
            created_by=self.me,
            kind=mode,
            source_message_id=answered,
            to_addrs=recipients["to"],
            cc_addrs=recipients["cc"],
            bcc_addrs=recipients["bcc"],
            subject=subject,
            body=body,
            in_reply_to=in_reply_to,
            refs=refs or None,
            attachments=files,
            size=size,
            message_id_header=make_msgid(domain=domain),
            status=OutboxStatus.QUEUED.value,
        )
        link_to = [[str(t), str(i)] for t, i in raw.get("link_to") or [] if t and i]
        out.link_to = link_to or (replaces.link_to if replaces is not None else None)
        self.session.add(out)
        self.session.flush()
        record(
            self.session,
            "mail_send",
            "mailbox",
            mb.id,
            changes={"recipients": total, "size": size, "attachments": len(files)},
        )
        return out

    def outbox(self, mb: Mailbox, *, limit: int = 50) -> list[MailOutbox]:
        """Letters waiting or failed, and the ones the server accepted in the last day."""
        recent = utcnow() - SENT_SHOWN
        return list(
            self.session.scalars(
                select(MailOutbox)
                .where(
                    MailOutbox.mailbox_id == mb.id,
                    (MailOutbox.status != OutboxStatus.SENT.value) | (MailOutbox.sent_at >= recent),
                )
                # What needs a person comes first: it must not fall off the list.
                .order_by(MailOutbox.status.in_(BY_HAND).desc(), MailOutbox.created_at.desc())
                .limit(limit)
            )
        )

    def queued_counts(self, boxes: Sequence[Mailbox]) -> dict[str, int]:
        """Letters still waiting to be sent, per mailbox."""
        ids = [b.id for b in boxes]
        if not ids:
            return {}
        rows = self.session.execute(
            select(MailOutbox.mailbox_id, func.count())
            .where(
                MailOutbox.mailbox_id.in_(ids),
                MailOutbox.status.in_((OutboxStatus.QUEUED.value, OutboxStatus.SENDING.value)),
            )
            .group_by(MailOutbox.mailbox_id)
        )
        return {mid: int(n) for mid, n in rows}

    def outbox_item(self, outbox_id: str) -> MailOutbox:
        item = self.session.get(MailOutbox, outbox_id)
        if item is None or self.access(item.mailbox_id) is None:
            raise NotFound(f"MailOutbox {outbox_id}")
        return item

    @_gives_back
    def retry(self, item: MailOutbox, *, confirm: bool = False, sender: str | None = None) -> bool:
        """Put the same row back in the queue (never a second letter). Only a failed or
        paused row is touched, in one guarded UPDATE, so a double click, a second tab or a
        worker racing it cannot queue it twice. A letter the server may have taken already
        (``unconfirmed``) needs ``confirm``; a paused one too, unless ``sender`` names the
        address it goes from. ``sender`` (without it, the address as this
        request read it): nothing happens if the mailbox has another by now. False: nothing
        changed."""
        self.require_write(item.mailbox_id)
        seen = sender if sender is not None else self.mailbox(item.mailbox_id).address
        if self._lock(item.mailbox_id).address != seen:
            self.session.rollback()
            return False
        unconfirmed = item.last_error == "unconfirmed"
        allowed = BY_HAND if confirm or sender is not None else (OutboxStatus.ERROR.value,)
        q = update(MailOutbox).where(MailOutbox.id == item.id, MailOutbox.status.in_(allowed))
        if not confirm:
            q = q.where(MailOutbox.last_error.is_(None) | (MailOutbox.last_error != "unconfirmed"))
        changed = self.session.execute(
            q.values(
                status=OutboxStatus.QUEUED.value,
                attempts=0,
                next_attempt_at=None,
                last_error=None,
                updated_at=utcnow(),
            ).execution_options(synchronize_session=False)
        ).rowcount  # type: ignore[attr-defined]
        if not changed:
            self.session.rollback()
            return False
        self.session.refresh(item)
        record(
            self.session,
            "mail_retry",
            "mailbox",
            item.mailbox_id,
            changes={"unconfirmed": unconfirmed},
        )
        return True

    def rewritable(self, outbox_id: str) -> MailOutbox:
        """An unsent letter that waits for a person, to be opened as a new one."""
        item = self.outbox_item(outbox_id)
        self.require_write(item.mailbox_id)
        if item.status not in BY_HAND:
            raise LetterGone
        return item

    def is_written(self, mb: Mailbox, raw: Mapping[str, Any], files: int) -> bool:
        """Whether this very letter of the same person is there already (a double click)."""
        try:
            to, cc, bcc = (split_addresses(raw.get(k)) for k in ("to", "cc", "bcc"))
        except ValueError:
            return False
        rows = self.session.scalars(
            select(MailOutbox).where(
                MailOutbox.mailbox_id == mb.id,
                MailOutbox.created_by == self.me,
                MailOutbox.subject == _subject(raw),
                MailOutbox.body == str(raw.get("body") or ""),
            )
        )
        return any(
            (o.to_addrs, o.cc_addrs, o.bcc_addrs, len(o.attachments or [])) == (to, cc, bcc, files)
            for o in rows
        )

    def letter_values(self, item: MailOutbox) -> dict[str, Any]:
        """The fields of the letter form. The hidden copy is shown to its author only, as
        everywhere else."""
        return {
            "mode": item.kind,
            "to": ", ".join(item.to_addrs or []),
            "cc": ", ".join(item.cc_addrs or []),
            "bcc": ", ".join(item.bcc_addrs or []) if item.created_by == self.me else "",
            "subject": item.subject,
            "body": item.body,
        }

    def _take_over(self, item: MailOutbox, kept: Sequence[int]) -> list[dict[str, object]]:
        """Remove the letter a new one replaces; its uploads named in ``kept`` (positions)
        move to the new one, the others go."""
        own = {i: a for i, a in enumerate(item.attachments or []) if a.get("own") and a.get("key")}
        gone = self.session.execute(
            delete(MailOutbox).where(MailOutbox.id == item.id, MailOutbox.status.in_(BY_HAND))
        ).rowcount  # type: ignore[attr-defined]
        if not gone:
            raise LetterGone
        if item.created_by != self.me:  # a shared mailbox: who did it and whose it was
            record(
                self.session,
                "mail_rewritten",
                "mailbox",
                item.mailbox_id,
                changes={"author": item.created_by},
            )
        dropped = [str(a["key"]) for i, a in own.items() if i not in kept]
        delete_after_commit(self.session, current_storage(), dropped)
        return [a for i, a in own.items() if i in kept]

    # ---- attachments from athlete documents -------------------------------------------------

    def athlete_documents(self, athlete_id: str) -> list[dict[str, Any]]:
        """Stored files of an athlete the actor may read: consent document, medical and
        insurance scans (each through its own permission and the athlete visibility)."""
        athlete = self.visible_athlete(athlete_id)
        if athlete is None:
            return []
        from app.core.modules.registry import ModuleAccess

        access = ModuleAccess(self.session, self.ctx.club_id)
        role = self.ctx.actor.role
        docs: list[dict[str, Any]] = []

        def add(key: str | None, label: str) -> None:
            if key and current_size(key) is not None:
                name = clean_name(document_name(key, label, athlete.full_name))
                docs.append({"key": key, "label": label, "name": name})

        if self.perms.can_read("athlete.documents"):
            add(athlete.consent_doc_key, "mail.doc.consent")
        if access.is_enabled("medical", role) and self.perms.can_read("medical"):
            for cert in self._rows("app.modules.medical.models", "MedicalCertificate", athlete.id):
                add(getattr(cert, "file_key", None), "mail.doc.medical")
        if access.is_enabled("insurance", role) and self.perms.can_read("athlete.insurance"):
            for policy in self._rows("app.modules.insurance.models", "InsurancePolicy", athlete.id):
                add(getattr(policy, "scan_key", None), "mail.doc.insurance")
        return docs

    def _rows(self, module_path: str, name: str, athlete_id: str) -> list[Any]:
        import importlib

        try:
            model = getattr(importlib.import_module(module_path), name)
        except (ImportError, AttributeError):
            return []
        stmt = select(model).where(
            model.athlete_id == athlete_id, model.club_id == self.ctx.club_id
        )
        if hasattr(model, "deleted_at"):
            stmt = stmt.where(model.deleted_at.is_(None))
        return list(self.session.scalars(stmt))

    # ---- shares -----------------------------------------------------------------------------

    def shares_of(self, mb: Mailbox) -> list[MailboxShare]:
        self.require_owner(mb.id)
        return list(
            self.session.scalars(
                select(MailboxShare)
                .where(MailboxShare.mailbox_id == mb.id, MailboxShare.deleted_at.is_(None))
                .order_by(MailboxShare.created_at)
            )
        )

    def share_candidates(self) -> list[User]:
        """Whom the owner may share a mailbox with: the club's staff but himself, and
        never the super-administrator for anybody else (``visible_users``)."""
        return list(
            self.session.scalars(
                select(User)
                .join(UserClub, UserClub.user_id == User.id)
                .where(
                    UserClub.club_id == self.ctx.club_id,
                    UserClub.role.in_((Role.ADMIN.value, Role.COACH.value)),
                    User.id != self.me,
                    User.deleted_at.is_(None),
                    User.is_active.is_(True),
                    visible_users(self.ctx.actor),
                )
                .order_by(User.display_name)
            )
        )

    def share_names(self, shares: Iterable[MailboxShare]) -> dict[str, str]:
        """The names of the people a mailbox is shared with, whoever they are: a share
        already given is a fact of the page, not a choice."""
        ids = {s.grantee_user_id for s in shares}
        if not ids:
            return {}
        rows = self.session.execute(select(User.id, User.display_name).where(User.id.in_(ids)))
        return {uid: name for uid, name in rows}

    def share(self, mb: Mailbox, grantee_user_id: str, level: str) -> MailboxShare:
        self.require_owner_write(mb.id)
        level = str(level or "").strip()
        if level not in LEVELS:
            raise ValidationFailed({"level": "mail.error.level"})
        grantee = str(grantee_user_id or "").strip()
        row = self.session.scalar(
            select(MailboxShare).where(
                MailboxShare.mailbox_id == mb.id, MailboxShare.grantee_user_id == grantee
            )
        )
        # A share given to someone the owner may not see (the super-administrator) keeps
        # its row on the page: its level may change, a new one is never his.
        kept = (
            row is not None
            and row.deleted_at is None
            and bool(kept_hidden(self.session, self.ctx.actor, [grantee]))
        )
        if not grantee or not (kept or grantee in {u.id for u in self.share_candidates()}):
            raise ValidationFailed({"grantee_user_id": "mail.error.grantee"})
        if row is None:
            row = MailboxShare(
                club_id=self.ctx.club_id,
                mailbox_id=mb.id,
                owner_user_id=self.me,
                grantee_user_id=grantee,
                level=level,
            )
            self.session.add(row)
        else:
            row.level = level
            row.deleted_at = None
            row.deleted_by = None
        self.session.flush()
        record(self.session, "mail_shared", "mailbox", mb.id, changes={"level": level})
        return row

    def get_share(self, share_id: str) -> MailboxShare:
        row = self.session.get(MailboxShare, share_id)
        if (
            row is None
            or row.deleted_at is not None
            or row.club_id != self.ctx.club_id
            or row.owner_user_id != self.me
            or self.access(row.mailbox_id) != OWNER
        ):
            raise NotFound(f"MailboxShare {share_id}")
        return row

    def revoke(self, row: MailboxShare) -> None:
        if row.owner_user_id != self.me:
            raise NotFound(f"MailboxShare {row.id}")
        self.require_owner_write(row.mailbox_id)
        row.deleted_at = utcnow()
        row.deleted_by = self.me
        self.session.flush()
        record(self.session, "mail_share_revoked", "mailbox", row.mailbox_id)

    # ---- people and links -------------------------------------------------------------------

    def visible_athlete(self, athlete_id: str | None) -> Athlete | None:
        if not athlete_id or not self.perms.can_read(CORE):
            return None
        try:
            return AthleteRepository(self.session, self.ctx).get(athlete_id)
        except NotFound:
            return None

    def _helper_label(self, helper_id: str) -> str | None:
        try:
            from app.modules.helpers.service import HelperService
        except ImportError:
            return None
        try:
            svc = HelperService(self.session, self.ctx)
            if not self.perms.can_read("helper"):
                return None
            return svc.get(helper_id).full_name
        except (NotFound, PermissionDenied):
            return None

    def _team_label(self, team_id: str) -> str | None:
        if not self.perms.can_read("team"):
            return None
        try:
            from app.core.i18n import get_translator
            from app.modules.teams.service import TeamService

            svc = TeamService(self.session, self.ctx, self.perms, get_translator("uk"))
            return str(svc.get(team_id).name)
        except (ImportError, NotFound):
            return None

    def links(self, msg: MailMessage) -> list[VisibleLink]:
        """Links the viewer may see: hidden athletes / helpers are left out entirely."""
        out: list[VisibleLink] = []
        rows = self.session.scalars(select(MailLink).where(MailLink.message_id == msg.id))
        can_contacts = self.perms.can_read(CONTACTS)
        for link in rows:
            label: str | None = None
            href = ""
            if link.entity_type == "athlete":
                if link.source == "auto" and not can_contacts:
                    continue
                athlete = self.visible_athlete(link.entity_id)
                if athlete is not None:
                    label, href = athlete.full_name, f"/athletes/{athlete.id}"
            elif link.entity_type == "helper":
                label = self._helper_label(link.entity_id)
                href = f"/helpers/{link.entity_id}"
            elif link.entity_type == "team":
                label = self._team_label(link.entity_id)
                href = f"/teams/{link.entity_id}"
            if label:
                out.append(
                    VisibleLink(link.id, link.entity_type, link.entity_id, label, href, link.source)
                )
        return out

    def add_link(self, msg: MailMessage, entity_type: str, entity_id: str) -> MailLink:
        self.require_write(msg.mailbox_id)
        label = None
        if entity_type == "athlete":
            athlete = self.visible_athlete(entity_id)
            label = athlete.full_name if athlete else None
        elif entity_type == "helper":
            label = self._helper_label(entity_id)
        elif entity_type == "team":
            label = self._team_label(entity_id)
        if not label:
            raise ValidationFailed({"entity_id": "mail.error.link"})
        row = self.session.scalar(
            select(MailLink).where(
                MailLink.message_id == msg.id,
                MailLink.entity_type == entity_type,
                MailLink.entity_id == entity_id,
            )
        )
        if row is None:
            row = MailLink(
                club_id=self.ctx.club_id,
                message_id=msg.id,
                entity_type=entity_type,
                entity_id=entity_id,
                source="manual",
                created_by=self.me,
            )
            self.session.add(row)
            self.session.flush()
            record(self.session, "mail_linked", entity_type, entity_id)
        return row

    def remove_link(self, link_id: str) -> None:
        row = self.session.get(MailLink, link_id)
        if row is None:
            raise NotFound(f"MailLink {link_id}")
        msg = self.message(row.message_id)
        self.require_write(msg.mailbox_id)
        if not any(v.id == row.id for v in self.links(msg)):
            raise NotFound(f"MailLink {link_id}")
        record(self.session, "mail_unlinked", row.entity_type, row.entity_id)
        self.session.delete(row)
        self.session.flush()

    def messages_for(
        self, entity_type: str, entity_id: str, *, limit: int = 20
    ) -> list[MailMessage]:
        """Messages of the viewer's own or shared mailboxes linked to a person."""
        ids = list(self.levels())
        if not ids:
            return []
        link = (MailLink.entity_type == entity_type) & (MailLink.entity_id == entity_id)
        if entity_type == "athlete" and not self.perms.can_read(CONTACTS):
            # An automatic link proves the address is the athlete's: contacts permission.
            link = link & (MailLink.source != "auto")
        return list(
            self.session.scalars(
                self._visible_messages()
                .join(MailLink, MailLink.message_id == MailMessage.id)
                .where(link)
                .order_by(MailMessage.sent_at.desc().nulls_last())
                .limit(limit)
            )
        )


def current_size(key: str) -> int | None:
    """Size of a stored file, or None when it is missing."""
    from app.core.storage import current_storage

    data = current_storage().get(key)
    return None if data is None else len(data)


def addresses_label(pairs: Sequence[Sequence[str]] | None) -> str:
    return ", ".join((p[0] or p[1]) for p in pairs or [] if len(p) == 2)
