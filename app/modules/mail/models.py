"""Mail module models.

A :class:`Mailbox` belongs to the user who connected it (``owner_user_id``) and is private
to that user: nobody else, club admins and the super-admin included, sees it unless the
owner shares it (:class:`MailboxShare`, ``read`` or ``write``). Message contents are
cached locally; they never go to the audit log (``__audit_exclude__``).
"""

from __future__ import annotations

from datetime import datetime
from enum import StrEnum

from sqlalchemy import (
    JSON,
    Boolean,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    String,
    Text,
    UniqueConstraint,
)
from sqlalchemy.orm import Mapped, mapped_column

from app.core.db import Base, BusinessModel, IdMixin, TimestampMixin


class ShareLevel(StrEnum):
    READ = "read"
    WRITE = "write"


class MailboxStatus(StrEnum):
    NEW = "new"  # never synced yet
    OK = "ok"
    ERROR = "error"  # temporary error (network, server); retried with backoff
    AUTH = "auth"  # the server rejected the login: the owner must fix the password
    PASSWORD = "password"  # noqa: S105 - status: stored password unreadable (other key)


class FolderRole(StrEnum):
    INBOX = "inbox"
    SENT = "sent"
    DRAFTS = "drafts"
    ARCHIVE = "archive"
    TRASH = "trash"
    SPAM = "spam"
    OTHER = "other"


class BodyState(StrEnum):
    NONE = "none"
    REQUESTED = "requested"
    READY = "ready"
    TOO_LARGE = "too_large"
    ERROR = "error"


class OutboxStatus(StrEnum):
    QUEUED = "queued"
    SENDING = "sending"
    SENT = "sent"
    ERROR = "error"
    # The mailbox became another account or server: sent only by an explicit click.
    PAUSED = "paused"


class Mailbox(BusinessModel, Base):
    __tablename__ = "mailbox"
    __table_args__ = (Index("ix_mailbox_club_owner", "club_id", "owner_user_id"),)
    __audit_exclude__ = frozenset(
        {
            "password_blob",
            "address",
            "username",
            "signature",
            "display_name",
            "last_error",
            "test_result",
            "last_sync_at",
            "next_sync_at",
            "attempts",
            "status",
            "test_status",
            "test_requested_at",
        }
    )

    owner_user_id: Mapped[str] = mapped_column(
        String(26), ForeignKey("user.id", ondelete="CASCADE"), index=True
    )
    display_name: Mapped[str] = mapped_column(String(200))
    address: Mapped[str] = mapped_column(String(254))
    provider: Mapped[str] = mapped_column(String(16), default="other")
    imap_host: Mapped[str] = mapped_column(String(253))
    imap_port: Mapped[int] = mapped_column(Integer, default=993)
    imap_security: Mapped[str] = mapped_column(String(16), default="ssl")
    smtp_host: Mapped[str] = mapped_column(String(253))
    smtp_port: Mapped[int] = mapped_column(Integer, default=465)
    smtp_security: Mapped[str] = mapped_column(String(16), default="ssl")
    username: Mapped[str] = mapped_column(String(254))
    password_blob: Mapped[str | None] = mapped_column(Text, nullable=True)
    signature: Mapped[str | None] = mapped_column(Text, nullable=True)
    # Append a copy of sent messages to the IMAP "Sent" folder (providers like Gmail do
    # it themselves).
    append_sent: Mapped[bool] = mapped_column(Boolean, default=True)
    sync_enabled: Mapped[bool] = mapped_column(Boolean, default=True)
    status: Mapped[str] = mapped_column(String(16), default=MailboxStatus.NEW.value)
    # Error code only (``auth``, ``network``, ``tls``, ``timeout``...), never server text
    # that could contain addresses or other personal data.
    last_error: Mapped[str | None] = mapped_column(String(64), nullable=True)
    last_sync_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    next_sync_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    attempts: Mapped[int] = mapped_column(Integer, default=0)
    # "Test connection": requested -> ok / error code, done by a background worker.
    test_status: Mapped[str | None] = mapped_column(String(16), nullable=True)
    test_result: Mapped[str | None] = mapped_column(String(64), nullable=True)
    test_requested_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )


class MailboxShare(BusinessModel, Base):
    """A mailbox shared by its owner with one user of the same club. ``write`` = may send
    and reply as that mailbox and change flags. Revoking soft-deletes the row; sharing
    again revives it. Grantees cannot reshare."""

    __tablename__ = "mailbox_share"
    __table_args__ = (UniqueConstraint("mailbox_id", "grantee_user_id"),)

    mailbox_id: Mapped[str] = mapped_column(
        String(26), ForeignKey("mailbox.id", ondelete="CASCADE"), index=True
    )
    owner_user_id: Mapped[str] = mapped_column(
        String(26), ForeignKey("user.id", ondelete="CASCADE"), index=True
    )
    grantee_user_id: Mapped[str] = mapped_column(
        String(26), ForeignKey("user.id", ondelete="CASCADE"), index=True
    )
    level: Mapped[str] = mapped_column(String(16), default=ShareLevel.READ.value)


class MailFolder(IdMixin, TimestampMixin, Base):
    __tablename__ = "mail_folder"
    __table_args__ = (UniqueConstraint("mailbox_id", "name"),)

    mailbox_id: Mapped[str] = mapped_column(
        String(26), ForeignKey("mailbox.id", ondelete="CASCADE"), index=True
    )
    name: Mapped[str] = mapped_column(String(500))  # IMAP name (modified UTF-7 decoded)
    raw_name: Mapped[str] = mapped_column(String(500))  # as the server sends it
    role: Mapped[str] = mapped_column(String(16), default=FolderRole.OTHER.value)
    uidvalidity: Mapped[int | None] = mapped_column(Integer, nullable=True)
    last_uid: Mapped[int] = mapped_column(Integer, default=0)
    unread: Mapped[int] = mapped_column(Integer, default=0)
    total: Mapped[int] = mapped_column(Integer, default=0)
    synced_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class MailMessage(IdMixin, TimestampMixin, Base):
    __tablename__ = "mail_message"
    __table_args__ = (
        UniqueConstraint("folder_id", "uidvalidity", "uid"),
        Index("ix_mail_message_folder_date", "folder_id", "sent_at"),
        Index("ix_mail_message_mailbox_thread", "mailbox_id", "thread_key"),
    )

    club_id: Mapped[str] = mapped_column(
        String(26), ForeignKey("club.id", ondelete="CASCADE"), index=True
    )
    mailbox_id: Mapped[str] = mapped_column(
        String(26), ForeignKey("mailbox.id", ondelete="CASCADE"), index=True
    )
    folder_id: Mapped[str] = mapped_column(
        String(26), ForeignKey("mail_folder.id", ondelete="CASCADE"), index=True
    )
    uid: Mapped[int] = mapped_column(Integer)
    uidvalidity: Mapped[int] = mapped_column(Integer)
    message_id: Mapped[str | None] = mapped_column(String(998), nullable=True, index=True)
    in_reply_to: Mapped[str | None] = mapped_column(String(998), nullable=True)
    refs: Mapped[str | None] = mapped_column(Text, nullable=True)
    thread_key: Mapped[str | None] = mapped_column(String(998), nullable=True)
    from_addr: Mapped[str | None] = mapped_column(String(254), nullable=True)
    from_name: Mapped[str | None] = mapped_column(String(300), nullable=True)
    to_addrs: Mapped[list[list[str]]] = mapped_column(JSON, default=list)  # [[name, addr]]
    cc_addrs: Mapped[list[list[str]]] = mapped_column(JSON, default=list)
    reply_to: Mapped[str | None] = mapped_column(String(254), nullable=True)
    subject: Mapped[str | None] = mapped_column(String(998), nullable=True)
    sent_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    snippet: Mapped[str | None] = mapped_column(String(300), nullable=True)
    size: Mapped[int] = mapped_column(Integer, default=0)
    seen: Mapped[bool] = mapped_column(Boolean, default=False)
    answered: Mapped[bool] = mapped_column(Boolean, default=False)
    flagged: Mapped[bool] = mapped_column(Boolean, default=False)
    has_attachments: Mapped[bool] = mapped_column(Boolean, default=False)
    body_state: Mapped[str] = mapped_column(String(16), default=BodyState.NONE.value)
    text_body: Mapped[str | None] = mapped_column(Text, nullable=True)
    # Already sanitized (allow-list); still rendered only inside a sandboxed iframe.
    html_body: Mapped[str | None] = mapped_column(Text, nullable=True)
    has_remote_images: Mapped[bool] = mapped_column(Boolean, default=False)
    # Casefolded subject + addresses + text for the local search (Cyrillic-safe).
    search_text: Mapped[str | None] = mapped_column(Text, nullable=True)
    # Local changes not yet written back to the server: {"seen": bool, "flagged": bool,
    # "move": role}. ``none_as_null``: None must be SQL NULL (the queries test IS NULL); a
    # JSON ``null`` made a message skip server flags forever.
    pending: Mapped[dict[str, object] | None] = mapped_column(
        JSON(none_as_null=True), nullable=True
    )
    removed: Mapped[bool] = mapped_column(Boolean, default=False)  # moved away / expunged


class MailAttachment(IdMixin, TimestampMixin, Base):
    __tablename__ = "mail_attachment"

    message_id: Mapped[str] = mapped_column(
        String(26), ForeignKey("mail_message.id", ondelete="CASCADE"), index=True
    )
    part_index: Mapped[int] = mapped_column(Integer)  # position among the attachments
    filename: Mapped[str] = mapped_column(String(255))
    content_type: Mapped[str] = mapped_column(String(127))
    size: Mapped[int] = mapped_column(Integer, default=0)
    storage_key: Mapped[str | None] = mapped_column(String(255), nullable=True)
    requested: Mapped[bool] = mapped_column(Boolean, default=False)


class MailLink(IdMixin, TimestampMixin, Base):
    """A message linked to a person or a team of the club. ``auto`` links come from an
    address match during sync; they are shown only to viewers who may see that person."""

    __tablename__ = "mail_link"
    __table_args__ = (UniqueConstraint("message_id", "entity_type", "entity_id"),)

    club_id: Mapped[str] = mapped_column(
        String(26), ForeignKey("club.id", ondelete="CASCADE"), index=True
    )
    message_id: Mapped[str] = mapped_column(
        String(26), ForeignKey("mail_message.id", ondelete="CASCADE"), index=True
    )
    entity_type: Mapped[str] = mapped_column(String(16))  # athlete / helper / team
    entity_id: Mapped[str] = mapped_column(String(26), index=True)
    source: Mapped[str] = mapped_column(String(8), default="auto")  # auto / manual
    created_by: Mapped[str | None] = mapped_column(String(26), nullable=True)


class MailOutbox(IdMixin, TimestampMixin, Base):
    """A message waiting to be sent (or sent / failed) by the ``mail.send`` worker."""

    __tablename__ = "mail_outbox"
    __table_args__ = (Index("ix_mail_outbox_status_next", "status", "next_attempt_at"),)

    club_id: Mapped[str] = mapped_column(
        String(26), ForeignKey("club.id", ondelete="CASCADE"), index=True
    )
    mailbox_id: Mapped[str] = mapped_column(
        String(26), ForeignKey("mailbox.id", ondelete="CASCADE"), index=True
    )
    created_by: Mapped[str | None] = mapped_column(String(26), nullable=True)
    kind: Mapped[str] = mapped_column(String(16), default="new")  # new/reply/reply_all/forward
    source_message_id: Mapped[str | None] = mapped_column(String(26), nullable=True)
    to_addrs: Mapped[list[str]] = mapped_column(JSON, default=list)
    cc_addrs: Mapped[list[str]] = mapped_column(JSON, default=list)
    bcc_addrs: Mapped[list[str]] = mapped_column(JSON, default=list)
    subject: Mapped[str] = mapped_column(String(998), default="")
    body: Mapped[str] = mapped_column(Text, default="")
    in_reply_to: Mapped[str | None] = mapped_column(String(998), nullable=True)
    refs: Mapped[str | None] = mapped_column(Text, nullable=True)
    # [{"name": ..., "key": storage key, "type": content type, "size": n, "own": bool}]
    # ``own`` = uploaded for this message (deleted after sending).
    attachments: Mapped[list[dict[str, object]]] = mapped_column(JSON, default=list)
    size: Mapped[int] = mapped_column(Integer, default=0)
    message_id_header: Mapped[str | None] = mapped_column(String(998), nullable=True)
    status: Mapped[str] = mapped_column(String(16), default=OutboxStatus.QUEUED.value)
    attempts: Mapped[int] = mapped_column(Integer, default=0)
    next_attempt_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    last_error: Mapped[str | None] = mapped_column(String(64), nullable=True)
    sent_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    # Links to set on the copy in "Sent" once it is synced (e.g. composed from a profile).
    link_to: Mapped[list[list[str]] | None] = mapped_column(JSON, nullable=True)
