"""How long the program keeps letters (the owner's decision: 90 days).

The program holds a copy of what it synced: the letters of the mailboxes (received ones
and the copies of sent ones) with their bodies and downloaded attachments, and the
letters it sent itself (the outbox). A club keeps them ``mail.retention_days`` days
(30-365, 90 unless the club chose) while ``mail.retention`` is on; the daily
``mail.retention`` job removes the older ones from the database and from the disk.

**Nothing is ever deleted on the mail server**: this module issues no IMAP command
here, the letters stay in the mailbox itself and are read there with any mail program.

A removed letter does not come back with the next sync, for three reasons that hold
together:

* the folder's high-water mark (``mail_folder.last_uid``) is not touched by the removal,
  and a sync asks the server only for UIDs above it;
* every sync asks only for letters since the oldest day that is kept (``SINCE`` in
  ``sync_folder``; ``oldest_kept``): so a folder read from its start again (a new
  mailbox, a new folder, a server that renumbered the folder) stops at that day too,
  whatever ``SCM_MAIL_INITIAL_DAYS`` says;
* a letter whose own date is older than that (the server filed it later than it was
  written) is skipped when its headers are read; the sync logs how many (the number
  only). This follows from the rule below: by its date such a letter would be removed
  the same night. The price is a new letter from a sender whose clock is more than
  the retention behind: it is read on the mail server only.

The age of a letter is its ``Date`` (``sent_at``); when it has none, the moment the
program first saw it. The day is the club's: a letter goes on the day of the club's
calendar that is N days after its own.
"""

from __future__ import annotations

import logging
from datetime import UTC, datetime, time, timedelta

from sqlalchemy import delete, func, select
from sqlalchemy.orm import Session

from app.core import clock
from app.core.audit.service import record
from app.core.db import utcnow
from app.core.jobs import partly_failed
from app.core.modules.registry import ModuleAccess
from app.core.options import ClubOptions
from app.core.storage import current_storage, delete_after_commit
from app.modules.mail.models import (
    MailAttachment,
    MailFolder,
    MailLink,
    MailMessage,
    MailOutbox,
    OutboxStatus,
)
from app.modules.mail.options import RETENTION, RETENTION_DAYS

log = logging.getLogger(__name__)

CHUNK = 500


def oldest_kept(session: Session, club_id: str, now: datetime | None = None) -> datetime | None:
    """The first moment (UTC) whose letters the club still keeps: the start of the day,
    by the club's calendar, ``mail.retention_days - 1`` days before today. None: the
    club keeps everything."""
    options = ClubOptions(session, club_id)
    if not options.get(RETENTION):
        return None
    zone = clock.club_timezone(session, club_id)
    today = (now or utcnow()).astimezone(zone).date()
    first = today - timedelta(days=int(options.get(RETENTION_DAYS)) - 1)
    return datetime.combine(first, time.min, tzinfo=zone).astimezone(UTC)


def run(session: Session, *, now: datetime | None = None) -> dict[str, int]:
    """The ``mail.retention`` job: every club that has letters, one transaction each.
    Returns the number of removed letters by club. A club that fails is logged (the type
    of the error only) and the others go on; a second run finds nothing more to do."""
    now = now or utcnow()
    clubs = set(session.scalars(select(MailMessage.club_id).distinct()))
    clubs |= set(session.scalars(select(MailOutbox.club_id).distinct()))
    removed: dict[str, int] = {}
    for club_id in sorted(clubs):
        try:
            removed[club_id] = purge_club(session, club_id, now=now)
        except Exception as e:
            session.rollback()
            log.error("Mail retention failed for a club: %s", type(e).__name__)
            partly_failed(e)
    return removed


def purge_club(session: Session, club_id: str, *, now: datetime | None = None) -> int:
    """Remove the club's letters older than its retention; commits. Nothing while the
    module is switched off for the club (it does not work on the club's data then) or
    the club keeps everything."""
    if not ModuleAccess(session, club_id).is_enabled("mail"):
        return 0
    cutoff = oldest_kept(session, club_id, now)
    if cutoff is None:
        return 0
    storage = current_storage()
    age = func.coalesce(MailMessage.sent_at, MailMessage.created_at)
    # A letter with a change that is not on the server yet (read, flagged, moved) waits
    # until the sync has written it there.
    ids = list(
        session.scalars(
            select(MailMessage.id).where(
                MailMessage.club_id == club_id, age < cutoff, MailMessage.pending.is_(None)
            )
        )
    )
    folders: set[str] = set()
    for start in range(0, len(ids), CHUNK):
        chunk = ids[start : start + CHUNK]
        keys = session.scalars(
            select(MailAttachment.storage_key).where(
                MailAttachment.message_id.in_(chunk), MailAttachment.storage_key.is_not(None)
            )
        ).all()
        folders.update(
            session.scalars(
                select(MailMessage.folder_id).where(MailMessage.id.in_(chunk)).distinct()
            )
        )
        delete_after_commit(session, storage, keys)
        session.execute(delete(MailAttachment).where(MailAttachment.message_id.in_(chunk)))
        session.execute(delete(MailLink).where(MailLink.message_id.in_(chunk)))
        session.execute(delete(MailMessage).where(MailMessage.id.in_(chunk)))
    sent = _purge_outbox(session, club_id, cutoff)
    for folder in session.scalars(select(MailFolder).where(MailFolder.id.in_(folders))):
        _recount(session, folder)
    if ids or sent:
        # Counts only: nothing of a letter ever goes to the audit log.
        record(
            session,
            "purge",
            "mail_message",
            summary=f"automatic, older than {cutoff.date().isoformat()}: "
            f"messages={len(ids)}, outbox={sent}",
            club_id=club_id,
        )
    session.commit()
    return len(ids) + sent


def _purge_outbox(session: Session, club_id: str, cutoff: datetime) -> int:
    """The letters the program sent itself. One that is still waiting, or failed and can
    be sent again, is not a stored copy yet and stays. Only the files uploaded for the
    letter (``own``) go with it: the other attachments of the outbox are documents of
    athletes, which belong to their own records and are never touched here."""
    rows = session.scalars(
        select(MailOutbox).where(
            MailOutbox.club_id == club_id,
            MailOutbox.status == OutboxStatus.SENT.value,
            func.coalesce(MailOutbox.sent_at, MailOutbox.created_at) < cutoff,
        )
    ).all()
    storage = current_storage()
    for item in rows:
        own = [str(a["key"]) for a in item.attachments or [] if a.get("own") and a.get("key")]
        delete_after_commit(session, storage, own)
        session.delete(item)
    return len(rows)


def _recount(session: Session, folder: MailFolder) -> None:
    seen = session.scalars(
        select(MailMessage.seen).where(
            MailMessage.folder_id == folder.id, MailMessage.removed.is_(False)
        )
    ).all()
    folder.total = len(seen)
    folder.unread = sum(1 for s in seen if not s)
