"""Talking to mail servers, outside web requests: the ``mail.sync`` job and a background
worker that a request "kicks" (open a message, send, test the connection).

Per mailbox, one IMAP connection per run:

1. local changes (read / flagged / moved) are written back (``STORE`` / ``MOVE``);
2. folders are listed and mapped to roles (SPECIAL-USE, then well-known names);
3. each folder: ``UIDVALIDITY`` checked (a change drops the folder's cache), new UIDs
   fetched incrementally (headers first; the first sync only the last
   ``SCM_MAIL_INITIAL_DAYS`` days and at most ``SCM_MAIL_INITIAL_MAX`` messages), flags
   of recent messages refreshed, messages deleted on the server removed; nothing older
   than the club's mail retention is fetched (``app.modules.mail.retention``);
4. requested bodies and attachments are downloaded, a few new bodies prefetched.

Queued messages are sent over SMTP and, when the provider does not do it itself, a copy
is appended to "Sent". Errors are retried with backoff; a failing mailbox never blocks
the others; an authentication error stops the mailbox until the owner fixes it.
Message contents and server replies are never logged.
"""

from __future__ import annotations

import logging
import re
import threading
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from datetime import UTC, datetime, timedelta
from email.message import EmailMessage
from email.utils import format_datetime, formataddr
from typing import Any

from sqlalchemy import String, cast, select, update
from sqlalchemy.orm import Session

from app.core import mail_errors
from app.core.audit.service import record
from app.core.config import Settings, get_settings
from app.core.db import begin_write, get_db, utcnow
from app.core.jobs import partly_failed
from app.core.modules.registry import ModuleAccess
from app.core.storage import (
    Storage,
    current_storage,
    delete_after_commit,
    new_key,
    put_for_row,
    storage_settings,
)
from app.modules.mail import crypto, retention, transport
from app.modules.mail.models import (
    BodyState,
    FolderRole,
    MailAttachment,
    Mailbox,
    MailboxStatus,
    MailFolder,
    MailLink,
    MailMessage,
    MailOutbox,
    OutboxStatus,
)
from app.modules.mail.parse import (
    attachment_parts,
    parse_headers,
    parse_message,
    safe_filename,
    snippet_of,
)
from app.modules.mail.settings import MailEnv, mail_env
from app.modules.mail.transport import AuthFailed, ImapSession, MailError, ServerConfig

log = logging.getLogger(__name__)

BACKOFF_MINUTES = (2, 5, 15, 30, 60, 120, 240)
SEARCH_TEXT_LIMIT = 20_000
FLAG_REFRESH = 200
# A row left in "sending" this long was interrupted (restart, crash).
STALE_SENDING = timedelta(minutes=15)
ORPHAN_AGE = timedelta(days=1)


def storage_ext(filename: str) -> str:
    """Extension for a storage key (``[a-z0-9]{1,5}``) from any file name."""
    ext = filename.rsplit(".", 1)[-1] if "." in filename else ""
    return re.sub(r"[^a-z0-9]", "", ext.lower())[:5] or "bin"


def _permanent(e: MailError) -> bool:
    """The server refused this one command: retrying the same thing will not help."""
    return not e.transient and not isinstance(e, AuthFailed)


# Tests replace the launcher (run inline or collect) instead of starting threads.
launcher: Callable[[Callable[[], None]], None] | None = None
_locks: dict[str, threading.Lock] = {}
_locks_guard = threading.Lock()


def _aware(dt: datetime | None) -> datetime | None:
    if dt is None:
        return None
    return dt if dt.tzinfo else dt.replace(tzinfo=UTC)


@contextmanager
def mailbox_lock(mailbox_id: str, *, wait: bool = True) -> Iterator[bool]:
    with _locks_guard:
        lock = _locks.setdefault(mailbox_id, threading.Lock())
    got = lock.acquire(timeout=120 if wait else 0)
    try:
        yield got
    finally:
        if got:
            lock.release()


def launch(fn: Callable[[], None]) -> None:
    if launcher is not None:
        launcher(fn)
        return
    threading.Thread(target=fn, name="scm-mail-worker", daemon=True).start()


def kick(mailbox_id: str, settings: Settings) -> None:
    """Do the mailbox's pending work soon, in the background (called after a commit)."""
    launch(lambda: work_now(mailbox_id, settings))


def work_now(mailbox_id: str, settings: Settings, *, sync: bool = False) -> None:
    session = get_db().session()
    try:
        mb = session.get(Mailbox, mailbox_id)
        if mb is None or mb.deleted_at is not None:
            return
        with mailbox_lock(mailbox_id) as got:
            if got:
                process(session, mb, settings, sync=sync)
    except Exception as e:  # a background thread must never die loudly with data
        log.error("Mail worker failed for a mailbox: %s", type(e).__name__)
        session.rollback()
    finally:
        session.close()


# ---- configuration -----------------------------------------------------------------------


class PasswordMissing(Exception):
    pass


# What makes a mailbox the account a letter was written for.
ACCOUNT = ("address", "username", "imap_host", "imap_port", "imap_security")


def account(mb: Mailbox) -> tuple[Any, ...]:
    return tuple(getattr(mb, k) for k in ACCOUNT)


# What a connection is made with: a refusal says something about exactly this.
LOGIN = (*ACCOUNT, "smtp_host", "smtp_port", "smtp_security", "password_blob")


def login(mb: Mailbox) -> tuple[Any, ...]:
    return tuple(getattr(mb, k) for k in LOGIN)


def lock_mailbox(session: Session, mailbox_id: str) -> Mailbox | None:
    """The mailbox as it is saved now, and nobody else changes it before this transaction
    ends; None when it is disconnected. Whoever changes its letters takes it first, before
    any row of the outbox: then a change of the settings comes wholly before or wholly
    after, and two of them never wait for each other."""
    begin_write(session)
    mb = session.scalar(
        select(Mailbox)
        .where(Mailbox.id == mailbox_id)
        .with_for_update()
        .execution_options(populate_existing=True)
    )
    return mb if mb is not None and mb.deleted_at is None else None


def server_config(mb: Mailbox, settings: Settings, proto: str) -> ServerConfig:
    try:
        password = crypto.unseal(mb.password_blob, settings.resolved_secret_key())
    except crypto.PasswordUnreadable:
        raise PasswordMissing() from None
    return ServerConfig(
        host=getattr(mb, f"{proto}_host"),
        port=getattr(mb, f"{proto}_port"),
        security=getattr(mb, f"{proto}_security"),
        username=mb.username,
        password=password,
        timeout=mail_env().timeout_seconds,
    )


def _fail(mb: Mailbox, err: MailError, now: datetime) -> None:
    if isinstance(err, AuthFailed):
        mb.status = MailboxStatus.AUTH.value
        mb.last_error = "auth"
        mb.next_sync_at = None
        return
    mb.status = MailboxStatus.ERROR.value
    mb.last_error = err.code[:64]
    mb.attempts = (mb.attempts or 0) + 1
    minutes = BACKOFF_MINUTES[min(mb.attempts - 1, len(BACKOFF_MINUTES) - 1)]
    mb.next_sync_at = now + timedelta(minutes=minutes)


# ---- the run -----------------------------------------------------------------------------


def run_sync(
    session: Session, settings: Settings | None = None, *, now: datetime | None = None
) -> dict[str, int]:
    """The ``mail.sync`` job: every due mailbox of every club, one after another."""
    settings = settings or get_settings()
    now = now or utcnow()
    stats = {"mailboxes": 0, "errors": 0}
    ids = list(
        session.scalars(
            select(Mailbox.id).where(Mailbox.deleted_at.is_(None), Mailbox.sync_enabled.is_(True))
        )
    )
    for mailbox_id in ids:
        mb = session.get(Mailbox, mailbox_id)
        if mb is None or not is_active(session, mb):
            continue
        due = _due(mb, now) or mb.test_status == "requested" or _has_work(session, mb)
        if not due:
            continue
        with mailbox_lock(mailbox_id, wait=False) as got:
            if not got:
                continue
            try:
                process(session, mb, settings, sync=_due(mb, now), now=now)
                stats["mailboxes"] += 1
            except Exception as e:
                session.rollback()
                stats["errors"] += 1
                log.error("Mail sync failed for a mailbox: %s", type(e).__name__)
                partly_failed(e)
    return stats


def is_active(session: Session, mb: Mailbox) -> bool:
    """The module is on for the club and the owner still has an active account."""
    from app.core.models import User

    if not ModuleAccess(session, mb.club_id).is_enabled("mail"):
        return False
    owner = session.get(User, mb.owner_user_id)
    return owner is not None and owner.deleted_at is None and bool(owner.is_active)


def _due(mb: Mailbox, now: datetime) -> bool:
    if mb.status in (MailboxStatus.AUTH.value, MailboxStatus.PASSWORD.value):
        return False
    nxt = _aware(mb.next_sync_at)
    return nxt is None or nxt <= now


def _has_work(session: Session, mb: Mailbox) -> bool:
    if mb.status in (MailboxStatus.AUTH.value, MailboxStatus.PASSWORD.value):
        return False
    q = select(MailOutbox.id).where(
        MailOutbox.mailbox_id == mb.id, MailOutbox.status == OutboxStatus.QUEUED.value
    )
    if session.scalar(q.limit(1)):
        return True
    q2 = select(MailMessage.id).where(
        MailMessage.mailbox_id == mb.id,
        (MailMessage.body_state == BodyState.REQUESTED.value) | MailMessage.pending.is_not(None),
    )
    return session.scalar(q2.limit(1)) is not None


def process(
    session: Session,
    mb: Mailbox,
    settings: Settings,
    *,
    sync: bool = True,
    now: datetime | None = None,
) -> None:
    """All pending work of one mailbox (the caller holds the mailbox lock)."""
    now = now or utcnow()
    env = mail_env()
    storage = current_storage()
    # Read before this worker's turn came: another one or a save may have changed it.
    session.refresh(mb)
    if mb.deleted_at is not None:
        return
    # A new mailbox is synced at once, without waiting for the next ``mail.sync`` run.
    sync = sync or mb.last_sync_at is None
    if mb.test_status == "requested" and not run_test(session, mb, settings):
        return
    if mb.status in (MailboxStatus.AUTH.value, MailboxStatus.PASSWORD.value):
        session.commit()
        return
    used = login(mb)

    def still_used() -> bool:
        """Locks the mailbox. False: the settings were saved meanwhile, and what the old
        ones came to is not about the new ones; the worker of that save goes on."""
        return lock_mailbox(session, mb.id) is not None and login(mb) == used

    try:
        config = server_config(mb, settings, "imap")
    except PasswordMissing:
        if still_used():
            mb.status = MailboxStatus.PASSWORD.value
            mb.last_error = "password"
        session.commit()
        return
    imap: ImapSession | None = None
    try:
        imap = transport.connector(config)
        apply_pending(session, mb, imap)
        session.commit()
        if sync:
            sync_mailbox(session, mb, imap, env, now)
        fetch_requested(session, mb, imap, env, storage)
        if sync:
            prefetch(session, mb, imap, env)
        session.commit()
        if not still_used():
            session.commit()
            return
        mb.status = MailboxStatus.OK.value
        mb.last_error = None
        mb.attempts = 0
        mb.next_sync_at = None
        if sync:
            mb.last_sync_at = now
        session.commit()
    except MailError as e:
        session.rollback()
        if not still_used():
            session.commit()
            return
        _fail(mb, e, now)
        session.commit()
    finally:
        if imap is not None:
            imap.close()
    if mb.status not in (MailboxStatus.AUTH.value, MailboxStatus.PASSWORD.value):
        send_outbox(session, mb, settings, storage, now=now)


# ---- folders and messages ------------------------------------------------------------------


def sync_mailbox(
    session: Session, mb: Mailbox, imap: ImapSession, env: MailEnv, now: datetime
) -> None:
    remote = imap.folders()
    local = {
        f.raw_name: f
        for f in session.scalars(select(MailFolder).where(MailFolder.mailbox_id == mb.id))
    }
    seen_names: set[str] = set()
    for rf in remote:
        seen_names.add(rf.raw_name)
        role = transport.folder_role(rf).value
        folder = local.get(rf.raw_name)
        if folder is None:
            folder = MailFolder(
                mailbox_id=mb.id, name=rf.name[:500], raw_name=rf.raw_name[:500], role=role
            )
            session.add(folder)
            session.flush()
            local[rf.raw_name] = folder
        else:
            folder.role = role
            folder.name = rf.name[:500]
    for name, folder in local.items():
        if name not in seen_names:
            session.delete(folder)
    session.flush()
    # One folder per role (the first wins), the rest stay "other".
    taken: set[str] = set()
    for folder in sorted(local.values(), key=lambda f: f.raw_name):
        if folder.raw_name not in seen_names:
            continue
        if folder.role != FolderRole.OTHER.value:
            if folder.role in taken:
                folder.role = FolderRole.OTHER.value
            taken.add(folder.role)
    session.commit()
    for folder in list(local.values()):
        if folder.raw_name not in seen_names:
            continue
        # Each folder is its own transaction: progress is kept and the database is not
        # locked while the next folder is read from the server.
        try:
            sync_folder(session, mb, folder, imap, env, now)
            session.commit()
        except MailError as e:
            if not _permanent(e):
                raise
            session.rollback()
            log.warning("Mail folder skipped: %s", e.code)


def sync_folder(
    session: Session,
    mb: Mailbox,
    folder: MailFolder,
    imap: ImapSession,
    env: MailEnv,
    now: datetime,
) -> list[MailMessage]:
    status = imap.select(folder.raw_name)
    if folder.uidvalidity != status.uidvalidity:
        # The server renumbered the folder: the cached copy is invalid.
        for old in session.scalars(select(MailMessage).where(MailMessage.folder_id == folder.id)):
            session.delete(old)
        folder.uidvalidity = status.uidvalidity
        folder.last_uid = 0
        session.commit()
    initial = folder.last_uid == 0
    since = (now - timedelta(days=env.initial_days)).date() if initial else None
    # Letters older than the club keeps are not fetched: what the retention removed must
    # not come back, also when the folder is read from its start again.
    kept_from = retention.oldest_kept(session, mb.club_id, now)
    if kept_from is not None and (since is None or since < kept_from.date()):
        since = kept_from.date()
    uids = imap.uids_since(folder.last_uid + 1, since)
    if initial:
        uids = uids[-env.initial_max :]
    batch = uids[: env.batch]
    created: list[MailMessage] = []
    too_old = 0
    existing = set(
        session.scalars(
            select(MailMessage.uid).where(
                MailMessage.folder_id == folder.id, MailMessage.uidvalidity == status.uidvalidity
            )
        )
    )
    for head in imap.headers(batch):
        if head.uid in existing:
            continue
        try:
            h = parse_headers(head.header)
        except Exception as e:  # one malformed message must not stop the folder
            log.warning("Could not parse mail headers: %s", type(e).__name__)
            h = parse_headers(b"")
        sent = _aware(h.date)
        if kept_from is not None and sent is not None and sent < kept_from:
            # Filed by the server later than written (a moved or imported letter; rarely
            # a sender whose clock is wrong): by its own date the retention would remove
            # it the same night, so it is not taken at all. It stays on the server.
            too_old += 1
            continue
        flags = {f.lower() for f in head.flags}
        msg = MailMessage(
            club_id=mb.club_id,
            mailbox_id=mb.id,
            folder_id=folder.id,
            uid=head.uid,
            uidvalidity=status.uidvalidity,
            message_id=h.message_id,
            in_reply_to=h.in_reply_to,
            refs=h.refs,
            thread_key=h.thread_key,
            from_addr=h.from_addr,
            from_name=h.from_name,
            to_addrs=h.to,
            cc_addrs=h.cc,
            reply_to=h.reply_to,
            subject=h.subject,
            sent_at=h.date,
            size=head.size,
            seen="\\seen" in flags,
            answered="\\answered" in flags,
            flagged="\\flagged" in flags,
            has_attachments=h.has_attachments,
            body_state=BodyState.NONE.value,
        )
        msg.search_text = search_text(msg)
        session.add(msg)
        created.append(msg)
    if batch:
        folder.last_uid = max(folder.last_uid, max(batch))
    session.commit()
    if too_old:
        # The number only: nothing of a letter goes to the log.
        log.info(
            "Mail sync: %d letter(s) dated before the club's mail retention were left on "
            "the server only",
            too_old,
        )
    _refresh_flags(session, folder, imap, status.uidvalidity)
    for msg in created:
        auto_link(session, mb, msg)
    _recount(session, folder)
    folder.synced_at = now
    return created


def _refresh_flags(
    session: Session, folder: MailFolder, imap: ImapSession, uidvalidity: int
) -> None:
    """Server -> local flags for recent messages; deleted on the server -> removed."""
    known = list(
        session.scalars(
            select(MailMessage)
            .where(
                MailMessage.folder_id == folder.id,
                MailMessage.uidvalidity == uidvalidity,
                MailMessage.pending.is_(None),
            )
            .order_by(MailMessage.uid.desc())
            .limit(FLAG_REFRESH)
        )
    )
    if not known:
        return
    remote = imap.flags([m.uid for m in known])
    for msg in known:
        flags = remote.get(msg.uid)
        if flags is None:
            session.delete(msg)
            continue
        low = {f.lower() for f in flags}
        msg.seen = "\\seen" in low
        msg.flagged = "\\flagged" in low
        msg.answered = "\\answered" in low
    session.flush()


def _recount(session: Session, folder: MailFolder) -> None:
    rows = list(
        session.scalars(
            select(MailMessage.seen).where(
                MailMessage.folder_id == folder.id, MailMessage.removed.is_(False)
            )
        )
    )
    folder.total = len(rows)
    folder.unread = sum(1 for seen in rows if not seen)


def search_text(msg: MailMessage) -> str:
    parts = [
        msg.subject or "",
        msg.from_name or "",
        msg.from_addr or "",
        " ".join(f"{n} {a}" for n, a in (msg.to_addrs or []) + (msg.cc_addrs or [])),
        msg.text_body or msg.snippet or "",
    ]
    return " ".join(" ".join(parts).casefold().split())[:SEARCH_TEXT_LIMIT]


# ---- local changes back to the server --------------------------------------------------------


def apply_pending(session: Session, mb: Mailbox, imap: ImapSession) -> None:
    # Older versions stored "no pending change" as JSON null: make those rows SQL NULL so
    # they take server flags again (one cheap UPDATE, a no-op once healed).
    session.execute(
        update(MailMessage)
        .where(MailMessage.mailbox_id == mb.id, cast(MailMessage.pending, String) == "null")
        .values(pending=None)
    )
    rows = list(
        session.scalars(
            select(MailMessage).where(
                MailMessage.mailbox_id == mb.id, MailMessage.pending.is_not(None)
            )
        )
    )
    folders = {
        f.id: f for f in session.scalars(select(MailFolder).where(MailFolder.mailbox_id == mb.id))
    }
    # Nothing is held while the server is asked: each answer is written down on its own.
    session.commit()
    by_role = {f.role: f for f in folders.values()}
    for folder_id in {m.folder_id for m in rows}:
        folder = folders.get(folder_id)
        if folder is None:
            continue
        # What is sent now; what is changed here meanwhile stays for the next run.
        mine = [(m, dict(m.pending or {})) for m in rows if m.folder_id == folder_id]
        try:
            status = imap.select(folder.raw_name, readonly=False)
        except MailError as e:
            if not _permanent(e):
                raise
            for msg, asked in mine:  # the folder is gone or refuses changes: give up on them
                _settle(session, msg, asked)
            continue
        for msg, asked in mine:
            try:
                gone = _apply_one(imap, msg, asked, status, folder, by_role)
            except MailError as e:
                if not _permanent(e):
                    raise
                gone = False
            _settle(session, msg, asked, gone=gone)
        begin_write(session)
        # Another account may have been set meanwhile, and the folders went with the old one.
        if session.scalar(select(MailFolder.id).where(MailFolder.id == folder.id)) is not None:
            _recount(session, folder)
        session.commit()


def _apply_one(
    imap: ImapSession,
    msg: MailMessage,
    asked: dict[str, object],
    status: transport.FolderStatus,
    folder: MailFolder,
    by_role: dict[str, MailFolder],
) -> bool:
    """Ask the server for these changes. True: the letter is not in this folder any more."""
    if msg.uidvalidity != status.uidvalidity:
        return True
    for key, flag in (("seen", "\\Seen"), ("flagged", "\\Flagged"), ("answered", "\\Answered")):
        if key in asked:
            imap.store([msg.uid], flag, add=bool(asked[key]))
    target = asked.get("move")
    dest = by_role.get(target) if isinstance(target, str) else None
    if dest is None or dest.id == folder.id:
        return False
    imap.move([msg.uid], dest.raw_name)
    return True  # the moved copy arrives with a new UID on the next sync of ``dest``


def _settle(
    session: Session, msg: MailMessage, asked: dict[str, object], *, gone: bool = False
) -> None:
    """Write down that these changes are done (or given up), and nothing more: the letter
    may have been changed again while the server answered, or dropped from the copy."""
    begin_write(session)
    now = session.scalar(
        select(MailMessage)
        .where(MailMessage.id == msg.id)
        .with_for_update()
        .execution_options(populate_existing=True)
    )
    if now is not None and gone:
        session.delete(now)
    elif now is not None:
        left = {k: v for k, v in (now.pending or {}).items() if k not in asked or asked[k] != v}
        now.pending = left or None
        if "move" not in left:
            now.removed = False
    session.commit()


# ---- bodies and attachments -----------------------------------------------------------------


def fetch_body(session: Session, msg: MailMessage, imap: ImapSession, env: MailEnv) -> None:
    folder = session.get(MailFolder, msg.folder_id)
    if folder is None:
        return
    if msg.size and msg.size > env.max_message_mb * 1024 * 1024:
        msg.body_state = BodyState.TOO_LARGE.value
        return
    imap.select(folder.raw_name)
    raw = imap.message(msg.uid)
    if raw is None:
        msg.body_state = BodyState.ERROR.value
        return
    if len(raw) > env.max_message_mb * 1024 * 1024:
        msg.body_state = BodyState.TOO_LARGE.value
        return
    try:
        _parsed, body = parse_message(raw)
    except Exception as e:  # a broken message must not stop the run
        log.warning("Could not parse a mail message: %s", type(e).__name__)
        msg.body_state = BodyState.ERROR.value
        return
    msg.text_body = body.text
    msg.html_body = body.html
    msg.has_remote_images = body.remote_images
    msg.snippet = snippet_of(body.text)
    msg.has_attachments = bool(body.attachments)
    msg.body_state = BodyState.READY.value
    msg.search_text = search_text(msg)
    existing = {
        a.part_index: a
        for a in session.scalars(select(MailAttachment).where(MailAttachment.message_id == msg.id))
    }
    for info in body.attachments:
        if info.index in existing:
            continue
        session.add(
            MailAttachment(
                message_id=msg.id,
                part_index=info.index,
                filename=info.filename,
                content_type=info.content_type,
                size=info.size,
            )
        )
    session.flush()


def fetch_attachment(
    session: Session, att: MailAttachment, msg: MailMessage, imap: ImapSession, storage: Storage
) -> None:
    folder = session.get(MailFolder, msg.folder_id)
    if folder is None:
        return
    imap.select(folder.raw_name)
    raw = imap.message(msg.uid)
    att.requested = False
    if raw is None:
        return
    parsed, _body = parse_message(raw)
    parts = attachment_parts(parsed)
    if att.part_index >= len(parts):
        return
    payload = parts[att.part_index].get_payload(decode=True)
    data = payload if isinstance(payload, bytes) else b""
    key = new_key(msg.club_id, "mail", storage_ext(safe_filename(att.filename, att.part_index)))
    put_for_row(session, storage, key, data)
    att.storage_key = key
    att.size = len(data)


def fetch_requested(
    session: Session, mb: Mailbox, imap: ImapSession, env: MailEnv, storage: Storage
) -> None:
    for msg in session.scalars(
        select(MailMessage).where(
            MailMessage.mailbox_id == mb.id, MailMessage.body_state == BodyState.REQUESTED.value
        )
    ).all():
        fetch_body(session, msg, imap, env)
        session.commit()
    rows = session.execute(
        select(MailAttachment, MailMessage)
        .join(MailMessage, MailMessage.id == MailAttachment.message_id)
        .where(MailMessage.mailbox_id == mb.id, MailAttachment.requested.is_(True))
    ).all()
    for att, msg in rows:
        try:
            fetch_attachment(session, att, msg, imap, storage)
        except MailError:
            raise
        except Exception as e:  # e.g. the disk is full: do not ask again on every run
            log.warning("Could not save a mail attachment: %s", type(e).__name__)
            att.requested = False
        session.commit()


def prefetch(session: Session, mb: Mailbox, imap: ImapSession, env: MailEnv) -> None:
    if env.prefetch_bodies <= 0:
        return
    inbox = session.scalar(
        select(MailFolder).where(
            MailFolder.mailbox_id == mb.id, MailFolder.role == FolderRole.INBOX.value
        )
    )
    if inbox is None:
        return
    rows = session.scalars(
        select(MailMessage)
        .where(
            MailMessage.folder_id == inbox.id,
            MailMessage.body_state == BodyState.NONE.value,
            MailMessage.removed.is_(False),
        )
        .order_by(MailMessage.uid.desc())
        .limit(env.prefetch_bodies)
    ).all()
    for msg in rows:
        fetch_body(session, msg, imap, env)
        session.commit()


# ---- links to people --------------------------------------------------------------------------


def auto_link(session: Session, mb: Mailbox, msg: MailMessage) -> None:
    """Link a message to athletes / helpers of the club whose e-mail appears in it. The
    links are shown only to viewers who may see that person (see ``MailService.links``)."""
    own = mb.address.lower()
    addrs = {a for _n, a in (msg.to_addrs or []) + (msg.cc_addrs or [])}
    if msg.from_addr:
        addrs.add(msg.from_addr)
    addrs.discard(own)
    targets: list[tuple[str, str, str]] = []
    if addrs:
        from app.modules.athletes.models import Athlete

        for athlete_id in session.scalars(
            select(Athlete.id).where(
                Athlete.club_id == mb.club_id,
                Athlete.deleted_at.is_(None),
                Athlete.email.in_(addrs),
            )
        ):
            targets.append(("athlete", athlete_id, "auto"))
        try:
            from app.modules.helpers.models import Helper
        except ImportError:
            Helper = None  # type: ignore[assignment,misc]
        if Helper is not None:
            for helper_id in session.scalars(
                select(Helper.id).where(
                    Helper.club_id == mb.club_id,
                    Helper.deleted_at.is_(None),
                    Helper.email.in_(addrs),
                )
            ):
                targets.append(("helper", helper_id, "auto"))
    if msg.message_id:
        out = session.scalar(
            select(MailOutbox).where(
                MailOutbox.mailbox_id == mb.id,
                MailOutbox.message_id_header == msg.message_id,
                MailOutbox.link_to.is_not(None),
            )
        )
        if out is not None:
            targets.extend((t, i, "manual") for t, i in out.link_to or [])
    seen: set[tuple[str, str]] = set()
    for entity_type, entity_id, source in targets:
        if (entity_type, entity_id) in seen:
            continue
        seen.add((entity_type, entity_id))
        session.add(
            MailLink(
                club_id=mb.club_id,
                message_id=msg.id,
                entity_type=entity_type,
                entity_id=entity_id,
                source=source,
            )
        )
    session.flush()


# ---- sending ----------------------------------------------------------------------------------


def build_message(mb: Mailbox, item: MailOutbox, storage: Storage) -> EmailMessage:
    msg = EmailMessage()
    msg["From"] = formataddr((" ".join((mb.display_name or "").split()), mb.address))
    msg["To"] = ", ".join(item.to_addrs or [])
    if item.cc_addrs:
        msg["Cc"] = ", ".join(item.cc_addrs)
    msg["Subject"] = " ".join((item.subject or "").split())
    msg["Date"] = format_datetime(utcnow())
    msg["Message-ID"] = item.message_id_header or ""
    if item.in_reply_to:
        msg["In-Reply-To"] = item.in_reply_to
    if item.refs:
        msg["References"] = item.refs
    msg["X-Mailer"] = "Sport Club Manager"
    msg.set_content(item.body or "")
    for att in item.attachments or []:
        data = storage.get(str(att.get("key")))
        if data is None:
            raise MailError("attachment_missing", transient=False)
        ctype = str(att.get("type") or "application/octet-stream")
        if "/" not in ctype:
            ctype = "application/octet-stream"
        maintype, subtype = ctype.split("/", 1)
        msg.add_attachment(
            data, maintype=maintype, subtype=subtype, filename=str(att.get("name") or "file")
        )
    return msg


def send_outbox(
    session: Session,
    mb: Mailbox,
    settings: Settings,
    storage: Storage,
    *,
    now: datetime | None = None,
) -> int:
    now = now or utcnow()
    env = mail_env()
    # The settings may have been saved since this worker read them: a letter goes from the
    # account that is saved now, and stops if that changes on the way.
    if lock_mailbox(session, mb.id) is None:
        session.commit()
        return 0
    # Interrupted sends (restart, crash) may or may not have gone out: never resend them
    # automatically, show them as an error the user can retry.
    session.execute(
        update(MailOutbox)
        .where(
            MailOutbox.mailbox_id == mb.id,
            MailOutbox.status == OutboxStatus.SENDING.value,
            MailOutbox.updated_at < now - STALE_SENDING,
        )
        .values(status=OutboxStatus.ERROR.value, last_error="unconfirmed")
    )
    session.commit()
    was, used = account(mb), login(mb)
    items = [
        i
        for i in session.scalars(
            select(MailOutbox)
            .where(MailOutbox.mailbox_id == mb.id, MailOutbox.status == OutboxStatus.QUEUED.value)
            .order_by(MailOutbox.created_at)
        )
        if _aware(i.next_attempt_at) is None or _aware(i.next_attempt_at) <= now  # type: ignore[operator]
    ]
    if not items:
        return 0
    try:
        smtp = server_config(mb, settings, "smtp")
    except PasswordMissing:
        if lock_mailbox(session, mb.id) is not None and login(mb) == used:
            mb.status = MailboxStatus.PASSWORD.value
            mb.last_error = "password"
        session.commit()
        return 0
    sent = 0
    copies: list[bytes] = []
    for item in items:
        if lock_mailbox(session, mb.id) is None or login(mb) != used:
            session.commit()  # the worker of that save sends what still waits
            break
        # Claim the row atomically: another worker process may have taken it.
        claimed = session.execute(
            update(MailOutbox)
            .where(
                MailOutbox.id == item.id,
                MailOutbox.status == OutboxStatus.QUEUED.value,
            )
            # The moment of this letter, not of the run: that may have begun long ago.
            .values(status=OutboxStatus.SENDING.value, updated_at=max(now, utcnow()))
            .execution_options(synchronize_session=False)
        ).rowcount  # type: ignore[attr-defined]
        session.commit()
        if not claimed:
            continue
        session.refresh(item)
        try:
            message = build_message(mb, item, storage)
            raw = message.as_bytes()
            rcpts = list(
                dict.fromkeys(
                    (item.to_addrs or []) + (item.cc_addrs or []) + (item.bcc_addrs or [])
                )
            )
            transport.sender(smtp, mb.address, rcpts, raw)
        except MailError as e:
            if lock_mailbox(session, mb.id) is None:
                session.commit()
                break
            if isinstance(e, AuthFailed):
                # Held by the mailbox, not failed: sent once the owner fixes the login.
                item.status = OutboxStatus.QUEUED.value
                item.next_attempt_at = None
                if login(mb) == used:
                    item.last_error = e.code[:64]
                    mb.status = MailboxStatus.AUTH.value
                    mb.last_error = f"smtp_{e.code}"[:64]
                else:  # the old login was refused, that is nothing about the new one
                    item.last_error = None
                    if account(mb) != was:  # it waits for a click (``_pause_letters``)
                        item.status = OutboxStatus.PAUSED.value
                session.commit()
                break
            item.attempts = (item.attempts or 0) + 1
            item.last_error = e.code[:64]
            if e.code != "unconfirmed" and e.transient and item.attempts < env.max_attempts:
                item.status = OutboxStatus.QUEUED.value
                minutes = BACKOFF_MINUTES[min(item.attempts - 1, len(BACKOFF_MINUTES) - 1)]
                item.next_attempt_at = now + timedelta(minutes=minutes)
                if account(mb) != was:
                    item.status = OutboxStatus.PAUSED.value
                    item.next_attempt_at = item.last_error = None
            else:
                item.status = OutboxStatus.ERROR.value
            session.commit()
            continue
        except Exception as e:  # never leave the row in "sending"
            session.rollback()
            log.error("Mail send failed: %s", type(e).__name__)
            if lock_mailbox(session, mb.id) is None:
                session.commit()
                break
            item.status = OutboxStatus.ERROR.value
            item.last_error = "internal"
            session.commit()
            continue
        if lock_mailbox(session, mb.id) is None:
            session.commit()
            break
        item.status = OutboxStatus.SENT.value
        item.sent_at = now
        item.last_error = None
        sent += 1
        if item.source_message_id and item.kind in ("reply", "reply_all"):
            src = session.get(MailMessage, item.source_message_id)
            if src is not None and src.mailbox_id == item.mailbox_id:
                src.answered = True
                src.pending = {**(src.pending or {}), "answered": True}
        own = [str(a["key"]) for a in item.attachments or [] if a.get("own") and a.get("key")]
        delete_after_commit(session, storage, own)
        item.attachments = [
            {**a, "key": None} if a.get("own") else a for a in item.attachments or []
        ]
        session.commit()
        copies.append(raw)
    if copies and account(mb) == was:
        _after_send(session, mb, settings, copies, now)
    return sent


def _after_send(
    session: Session, mb: Mailbox, settings: Settings, copies: list[bytes], now: datetime
) -> None:
    """Save copies in "Sent" (unless the provider does it) and refresh that folder, so the
    sent messages show up at once. The messages are sent already: errors are only logged."""
    sent_folder = session.scalar(
        select(MailFolder).where(
            MailFolder.mailbox_id == mb.id, MailFolder.role == FolderRole.SENT.value
        )
    )
    if sent_folder is None:
        return
    imap: ImapSession | None = None
    try:
        imap = transport.connector(server_config(mb, settings, "imap"))
        if mb.append_sent:
            for raw in copies:
                imap.append(sent_folder.raw_name, raw, seen=True)
        sync_folder(session, mb, sent_folder, imap, mail_env(), now)
        session.commit()
    except (MailError, PasswordMissing) as e:
        session.rollback()
        log.warning("Could not save a sent copy: %s", getattr(e, "code", type(e).__name__))
    finally:
        if imap is not None:
            imap.close()


# ---- test connection --------------------------------------------------------------------------


def smtp_check(config: ServerConfig) -> None:
    """Log in to the SMTP server without sending anything."""
    import smtplib
    import ssl

    ctx = ssl.create_default_context()
    try:
        if config.security == "ssl":
            smtp: smtplib.SMTP = smtplib.SMTP_SSL(
                config.host, config.port, context=ctx, timeout=config.timeout
            )
        else:
            smtp = smtplib.SMTP(config.host, config.port, timeout=config.timeout)
            if config.security == "starttls":
                smtp.starttls(context=ctx)
        with smtp:
            smtp.login(config.username, config.password)
    except smtplib.SMTPAuthenticationError as e:
        raise transport.smtp_auth_error(e.smtp_code) from None
    except smtplib.SMTPResponseException as e:
        raise MailError(f"smtp_{e.smtp_code}", transient=400 <= e.smtp_code < 500) from None
    except smtplib.SMTPException:
        raise MailError("server") from None
    except OSError as e:
        raise transport._map_os_error(e) from None


smtp_checker: Callable[[ServerConfig], None] = smtp_check


def _is_auth(code: str) -> bool:
    """A refused login (not a temporary one): the mailbox waits for its owner."""
    problem = mail_errors.classify(code)
    return problem is not None and problem.category.startswith("auth")


def _imap_check(config: ServerConfig) -> None:
    imap = transport.connector(config)
    try:
        imap.folders()
    finally:
        imap.close()


def run_test(session: Session, mb: Mailbox, settings: Settings) -> bool:
    """Check receiving (IMAP) and sending (SMTP) one after the other, each on its own: a
    failed IMAP login does not hide what SMTP says. ``test_result`` keeps both parts
    (``imap=ok smtp=auth_535``), codes only."""
    # A worker may have waited behind another worker or a new settings save.
    attempt = update(Mailbox).where(
        Mailbox.id == mb.id,
        Mailbox.deleted_at.is_(None),
        Mailbox.test_requested_at == mb.test_requested_at,
    )
    claimed = session.execute(
        attempt.where(Mailbox.test_status == "requested").values(test_status="running")
    ).rowcount  # type: ignore[attr-defined]
    session.commit()
    if not claimed:
        return False
    parts: dict[str, str] = {}
    try:
        configs = {
            "imap": server_config(mb, settings, "imap"),
            "smtp": server_config(mb, settings, "smtp"),
        }
    except PasswordMissing:
        parts = {"imap": "password", "smtp": "password"}
        configs = {}
    for stage, config in configs.items():
        try:
            (_imap_check if stage == "imap" else smtp_checker)(config)
            parts[stage] = "ok"
        except MailError as e:
            parts[stage] = e.code
        except Exception as e:  # one broken check must not hide the other
            log.error("Mail connection test failed: %s", type(e).__name__)
            parts[stage] = "internal"
    ok = parts["imap"] == "ok" and parts["smtp"] == "ok"
    # Never replace a newer request with results from the previous settings.
    saved = session.execute(
        attempt.where(Mailbox.test_status == "running").values(
            test_status="ok" if ok else "error",
            test_result=mail_errors.format_test(parts["imap"], parts["smtp"]),
        )
    ).rowcount  # type: ignore[attr-defined]
    if not saved:
        session.rollback()
        return False
    session.refresh(mb)  # its row is this transaction's now
    auth = next((s for s in ("imap", "smtp") if _is_auth(parts[s])), None)
    if parts["imap"] == "password":
        mb.status = MailboxStatus.PASSWORD.value
        mb.last_error = "password"
    elif auth is not None:
        mb.status = MailboxStatus.AUTH.value
        mb.last_error = "auth" if auth == "imap" else f"smtp_{parts[auth]}"[:64]
        mb.next_sync_at = None
    elif ok and mb.status in (MailboxStatus.AUTH.value, MailboxStatus.ERROR.value):
        mb.status = MailboxStatus.NEW.value
        mb.last_error = None
        mb.next_sync_at = None

    def outcome(stage: str) -> str:
        problem = mail_errors.classify(parts[stage], stage)
        return "ok" if problem is None else problem.category

    record(
        session,
        "mail_test",
        "mailbox",
        mb.id,
        changes={"imap": outcome("imap"), "smtp": outcome("smtp")},
        club_id=mb.club_id,
    )
    session.commit()
    return True


# ---- local cache retention --------------------------------------------------------------------


def cleanup(session: Session, *, now: datetime | None = None) -> int:
    """Drop bodies and downloaded attachments of old messages (downloaded again on
    demand). Returns the number of messages trimmed."""
    env = mail_env()
    now = now or utcnow()
    sweep_orphans(session, now=now)
    if env.cache_days <= 0:
        return 0
    cutoff = now - timedelta(days=env.cache_days)
    storage = current_storage()
    trimmed = 0
    rows = session.scalars(
        select(MailMessage).where(
            MailMessage.body_state == BodyState.READY.value, MailMessage.sent_at < cutoff
        )
    ).all()
    for msg in rows:
        msg.text_body = None
        msg.html_body = None
        msg.body_state = BodyState.NONE.value
        msg.search_text = search_text(msg)
        for att in session.scalars(
            select(MailAttachment).where(
                MailAttachment.message_id == msg.id, MailAttachment.storage_key.is_not(None)
            )
        ):
            delete_after_commit(session, storage, [att.storage_key])
            att.storage_key = None
        trimmed += 1
    session.commit()
    return trimmed


def sweep_orphans(session: Session, *, now: datetime | None = None) -> int:
    """Delete files of the ``mail`` storage area that nothing refers to any more: cached
    attachments of messages that were deleted, moved or re-numbered on the server, and
    uploads of unsent messages that were dropped. Private mail must not stay on disk."""
    now = now or utcnow()
    referenced = {
        k
        for k in session.scalars(
            select(MailAttachment.storage_key).where(MailAttachment.storage_key.is_not(None))
        )
        if k
    }
    for attachments in session.scalars(select(MailOutbox.attachments)):
        for a in attachments or []:
            if a.get("own") and a.get("key"):
                referenced.add(str(a["key"]))
    root = storage_settings().uploads_dir
    storage = current_storage()
    removed = 0
    if not root.is_dir():
        return 0
    limit = (now - ORPHAN_AGE).timestamp()
    for club_dir in root.iterdir():
        folder = club_dir / "mail"
        if not folder.is_dir():
            continue
        for path in folder.iterdir():
            key = f"{club_dir.name}/mail/{path.name}"
            # Young files may belong to a request that has not committed yet.
            if path.is_file() and key not in referenced and path.stat().st_mtime < limit:
                storage.delete(key)
                removed += 1
    return removed
