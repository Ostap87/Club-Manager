"""Telegram hub tables.

Message texts, chat ids and phone numbers must never reach the audit log, so the chats,
the messages and the posts are not audited automatically: the service writes explicit
entries with counts and hashed chat ids instead. The club's own templates and settings
hold nothing of the kind and are audited as any table.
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
    false,
)
from sqlalchemy.orm import Mapped, mapped_column

from app.core.db import Base, BusinessModel, IdMixin, TenantMixin, TimestampMixin


class ChatKind(StrEnum):
    CHANNEL = "channel"
    GROUP = "group"
    SUPERGROUP = "supergroup"


class ChatStatus(StrEnum):
    PENDING = "pending"  # the bot was added; an admin has not confirmed it yet
    ACTIVE = "active"
    REMOVED = "removed"  # the bot left or was removed, or an admin unregistered it


class PostStatus(StrEnum):
    SCHEDULED = "scheduled"
    QUEUED = "queued"
    SENDING = "sending"
    SENT = "sent"
    FAILED = "failed"  # temporary: retried with backoff ("no connection")
    ERROR = "error"  # permanent (e.g. the bot cannot post there any more)
    DELETED = "deleted"
    CANCELLED = "cancelled"


class PendingAction(StrEnum):
    NONE = ""
    EDIT = "edit"
    DELETE = "delete"


class EntityType(StrEnum):
    ATHLETE = "athlete"
    GUARDIAN = "guardian"  # the athlete's parent / emergency contact
    HELPER = "helper"
    USER = "user"


class LinkSource(StrEnum):
    NOTIFICATIONS = "notifications"  # the user linked Telegram in notification settings
    CODE = "code"  # /start CODE from a link code made in the hub
    PHONE = "phone"  # a shared contact matched a phone number
    MANUAL = "manual"


class Direction(StrEnum):
    IN = "in"
    OUT = "out"


class MediaKind(StrEnum):
    PHOTO = "photo"
    DOCUMENT = "document"
    VOICE = "voice"


class MediaState(StrEnum):
    NONE = ""
    PENDING = "pending"  # to be downloaded by the job
    WAITING = "waiting"  # from a chat linked to nobody: downloaded once it is linked
    STORED = "stored"
    TOO_LARGE = "too_large"
    ERROR = "error"


class BroadcastStatus(StrEnum):
    QUEUED = "queued"
    SENDING = "sending"
    DONE = "done"
    CANCELLED = "cancelled"


class RecipientStatus(StrEnum):
    QUEUED = "queued"
    SENT = "sent"
    FAILED = "failed"  # temporary, retried
    ERROR = "error"  # permanent (bot blocked, chat not found)
    SKIPPED = "skipped"  # opted out after the broadcast was created
    CANCELLED = "cancelled"


class ScheduleMode(StrEnum):
    """What the bot answers to ``/events`` in a group."""

    OFF = "off"
    EVENTS = "events"  # competitions: name, dates, place
    PEOPLE = "people"  # also who is going (athletes with consent only)


class RequestStatus(StrEnum):
    OPEN = "open"
    ANSWERED = "answered"
    CLOSED = "closed"


class TgChat(BusinessModel, Base):
    """A channel or group the bot is an administrator of."""

    __tablename__ = "tg_chat"
    __audited__ = False
    __table_args__ = (Index("ix_tg_chat_club_chat", "club_id", "chat_id", unique=True),)

    chat_id: Mapped[str] = mapped_column(String(32))
    kind: Mapped[str] = mapped_column(String(16))
    title: Mapped[str] = mapped_column(String(255), default="")
    username: Mapped[str | None] = mapped_column(String(64), nullable=True)
    status: Mapped[str] = mapped_column(String(16), default=ChatStatus.PENDING.value)
    bot_status: Mapped[str | None] = mapped_column(String(32), nullable=True)
    can_post: Mapped[bool] = mapped_column(Boolean, default=False)
    can_pin: Mapped[bool] = mapped_column(Boolean, default=False)
    can_invite: Mapped[bool] = mapped_column(Boolean, default=False)
    # The team this group is for (teams module; no foreign key: teams is optional).
    team_id: Mapped[str | None] = mapped_column(String(26), nullable=True, index=True)
    # Who may post besides admins: user ids, and roles ("coach") for everyone of that role.
    post_user_ids: Mapped[list[str]] = mapped_column(JSON, default=list)
    post_roles: Mapped[list[str]] = mapped_column(JSON, default=list)
    store_messages: Mapped[bool] = mapped_column(Boolean, default=False)  # groups only
    check_requested: Mapped[bool] = mapped_column(Boolean, default=False)
    checked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    last_error: Mapped[str | None] = mapped_column(String(200), nullable=True)
    invite_link: Mapped[str | None] = mapped_column(String(255), nullable=True)
    invite_requested: Mapped[bool] = mapped_column(Boolean, default=False)
    # Groups: what ``/events`` answers, and whether members may send ``/ask`` requests.
    schedule_mode: Mapped[str] = mapped_column(
        String(16), default=ScheduleMode.OFF.value, server_default=ScheduleMode.OFF.value
    )
    allow_requests: Mapped[bool] = mapped_column(Boolean, default=False, server_default=false())


class TgPost(IdMixin, TimestampMixin, TenantMixin, Base):
    """A message the club posts to a channel or group (history with status)."""

    __tablename__ = "tg_post"
    __table_args__ = (Index("ix_tg_post_status_next", "status", "next_attempt_at"),)

    chat_ref_id: Mapped[str] = mapped_column(
        String(26), ForeignKey("tg_chat.id", ondelete="CASCADE"), index=True
    )
    author_user_id: Mapped[str | None] = mapped_column(String(26), nullable=True)
    template: Mapped[str | None] = mapped_column(String(32), nullable=True)
    text: Mapped[str] = mapped_column(Text, default="")  # Telegram HTML
    media_kind: Mapped[str | None] = mapped_column(String(16), nullable=True)
    media_key: Mapped[str | None] = mapped_column(String(255), nullable=True)
    media_name: Mapped[str | None] = mapped_column(String(255), nullable=True)
    silent: Mapped[bool] = mapped_column(Boolean, default=False)
    pin: Mapped[bool] = mapped_column(Boolean, default=False)
    scheduled_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    status: Mapped[str] = mapped_column(String(16), default=PostStatus.QUEUED.value)
    attempts: Mapped[int] = mapped_column(Integer, default=0)
    next_attempt_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    last_error: Mapped[str | None] = mapped_column(String(200), nullable=True)
    message_id: Mapped[int | None] = mapped_column(Integer, nullable=True)
    sent_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    edited_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    pending_action: Mapped[str] = mapped_column(String(8), default=PendingAction.NONE.value)
    # People left out of the text for missing consent (count only, shown in history).
    excluded: Mapped[int] = mapped_column(Integer, default=0)
    # An answer to a group member's request is sent as a reply to their message.
    reply_to_message_id: Mapped[int | None] = mapped_column(Integer, nullable=True)


class TgConversation(IdMixin, TimestampMixin, TenantMixin, Base):
    """A private chat of a person with the bot."""

    __tablename__ = "tg_conversation"
    __table_args__ = (
        Index("ix_tg_conversation_club_chat", "club_id", "chat_id", unique=True),
        Index("ix_tg_conversation_entity", "club_id", "entity_type", "entity_id"),
    )

    chat_id: Mapped[str] = mapped_column(String(32))
    username: Mapped[str | None] = mapped_column(String(64), nullable=True)
    name: Mapped[str] = mapped_column(String(200), default="")
    phone: Mapped[str | None] = mapped_column(String(32), nullable=True)  # from a shared contact
    entity_type: Mapped[str | None] = mapped_column(String(16), nullable=True)
    entity_id: Mapped[str | None] = mapped_column(String(26), nullable=True)
    link_source: Mapped[str | None] = mapped_column(String(16), nullable=True)
    linked_by: Mapped[str | None] = mapped_column(String(26), nullable=True)
    unread: Mapped[int] = mapped_column(Integer, default=0)
    last_message_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True, index=True
    )
    last_text: Mapped[str] = mapped_column(String(200), default="")
    opted_out: Mapped[bool] = mapped_column(Boolean, default=False)  # /stop
    blocked: Mapped[bool] = mapped_column(Boolean, default=False)  # the person blocked the bot


class TgMessage(IdMixin, TenantMixin, Base):
    """A message of a conversation, or of a group that stores messages."""

    __tablename__ = "tg_message"
    __table_args__ = (
        Index("ix_tg_message_conversation_at", "conversation_id", "created_at"),
        Index("ix_tg_message_status_next", "status", "next_attempt_at"),
    )

    conversation_id: Mapped[str | None] = mapped_column(
        String(26), ForeignKey("tg_conversation.id", ondelete="CASCADE"), nullable=True
    )
    chat_ref_id: Mapped[str | None] = mapped_column(
        String(26), ForeignKey("tg_chat.id", ondelete="CASCADE"), nullable=True, index=True
    )
    direction: Mapped[str] = mapped_column(String(4))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    author_user_id: Mapped[str | None] = mapped_column(String(26), nullable=True)
    sender_name: Mapped[str] = mapped_column(String(200), default="")
    tg_message_id: Mapped[int | None] = mapped_column(Integer, nullable=True)
    text: Mapped[str] = mapped_column(Text, default="")
    media_kind: Mapped[str | None] = mapped_column(String(16), nullable=True)
    media_file_id: Mapped[str | None] = mapped_column(String(255), nullable=True)
    media_size: Mapped[int | None] = mapped_column(Integer, nullable=True)
    media_name: Mapped[str | None] = mapped_column(String(255), nullable=True)
    media_mime: Mapped[str | None] = mapped_column(String(100), nullable=True)
    media_key: Mapped[str | None] = mapped_column(String(255), nullable=True)
    media_state: Mapped[str] = mapped_column(String(16), default=MediaState.NONE.value)
    # Outgoing replies: the send queue.
    status: Mapped[str | None] = mapped_column(String(16), nullable=True)
    attempts: Mapped[int] = mapped_column(Integer, default=0)
    next_attempt_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    last_error: Mapped[str | None] = mapped_column(String(200), nullable=True)


class TgRequest(IdMixin, TimestampMixin, TenantMixin, Base):
    """A question a group member asked the club with ``/ask`` in a group. Seen by the
    people who may post to that chat; the answer is a post replying to the message."""

    __tablename__ = "tg_request"
    __table_args__ = (Index("ix_tg_request_chat_status", "chat_ref_id", "status"),)

    chat_ref_id: Mapped[str] = mapped_column(
        String(26), ForeignKey("tg_chat.id", ondelete="CASCADE")
    )
    tg_message_id: Mapped[int | None] = mapped_column(Integer, nullable=True)
    sender_name: Mapped[str] = mapped_column(String(200), default="")
    text: Mapped[str] = mapped_column(Text, default="")
    status: Mapped[str] = mapped_column(String(16), default=RequestStatus.OPEN.value)
    answered_by: Mapped[str | None] = mapped_column(String(26), nullable=True)
    answered_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    post_id: Mapped[str | None] = mapped_column(String(26), nullable=True)


class TgBroadcast(IdMixin, TimestampMixin, TenantMixin, Base):
    """A private message to a selection of people with a linked Telegram account."""

    __tablename__ = "tg_broadcast"

    author_user_id: Mapped[str | None] = mapped_column(String(26), nullable=True)
    text: Mapped[str] = mapped_column(Text, default="")
    selection: Mapped[dict[str, str]] = mapped_column(JSON, default=dict)  # kind + id + label
    status: Mapped[str] = mapped_column(String(16), default=BroadcastStatus.QUEUED.value)
    total: Mapped[int] = mapped_column(Integer, default=0)
    without_telegram: Mapped[int] = mapped_column(Integer, default=0)
    sent: Mapped[int] = mapped_column(Integer, default=0)
    failed: Mapped[int] = mapped_column(Integer, default=0)
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class TgBroadcastRecipient(IdMixin, TenantMixin, Base):
    __tablename__ = "tg_broadcast_recipient"
    __table_args__ = (
        Index("ix_tg_broadcast_recipient_status", "broadcast_id", "status", "next_attempt_at"),
    )

    broadcast_id: Mapped[str] = mapped_column(
        String(26), ForeignKey("tg_broadcast.id", ondelete="CASCADE")
    )
    chat_id: Mapped[str] = mapped_column(String(32))
    conversation_id: Mapped[str | None] = mapped_column(String(26), nullable=True)
    user_id: Mapped[str | None] = mapped_column(String(26), nullable=True)
    name: Mapped[str] = mapped_column(String(200), default="")
    status: Mapped[str] = mapped_column(String(16), default=RecipientStatus.QUEUED.value)
    attempts: Mapped[int] = mapped_column(Integer, default=0)
    next_attempt_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    last_error: Mapped[str | None] = mapped_column(String(200), nullable=True)
    sent_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class TgLinkCode(IdMixin, TimestampMixin, TenantMixin, Base):
    """A one-time code that links a private chat to an athlete, guardian or helper:
    the person sends ``/start CODE`` to the bot."""

    __tablename__ = "tg_link_code"

    code: Mapped[str] = mapped_column(String(16), unique=True)
    entity_type: Mapped[str] = mapped_column(String(16))
    entity_id: Mapped[str] = mapped_column(String(26))
    created_by: Mapped[str | None] = mapped_column(String(26), nullable=True)
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    used_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class TgTemplate(IdMixin, TimestampMixin, TenantMixin, Base):
    """A club's own text of a post template (the default text comes from i18n)."""

    __tablename__ = "tg_template"
    __audited__ = True
    __table_args__ = (Index("ix_tg_template_club_key", "club_id", "key", unique=True),)

    key: Mapped[str] = mapped_column(String(32))
    text: Mapped[str] = mapped_column(Text, default="")


class TgClubSettings(IdMixin, TimestampMixin, TenantMixin, Base):
    """Per-club settings: who besides admins sees conversations with unknown senders."""

    __tablename__ = "tg_club_settings"
    __audited__ = True
    __table_args__ = (Index("ix_tg_club_settings_club", "club_id", unique=True),)

    unlinked_user_ids: Mapped[list[str]] = mapped_column(JSON, default=list)


class TgState(Base):
    """Installation-wide key/value state (bot status from getMe / getWebhookInfo)."""

    __tablename__ = "tg_state"

    key: Mapped[str] = mapped_column(String(64), primary_key=True)
    value: Mapped[str] = mapped_column(Text, default="")
