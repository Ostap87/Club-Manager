"""Broadcasts: one message to many people, and what became of it for each of them.

The messages themselves are rows of the notifications' queue
(:class:`~app.modules.notifications.models.Delivery`): this module has no queue of its
own. A recipient row says who was to be told and points at the delivery that is on its
way now. The key of a delivery is made of the recipient and the channel
(:func:`.engine.key_of`) and is unique in the queue, so a person gets at most one
message per channel, however many workers run and however often somebody presses a button.
"""

from __future__ import annotations

from datetime import date, datetime
from enum import StrEnum
from typing import Any

from sqlalchemy import (
    JSON,
    Boolean,
    Date,
    DateTime,
    ForeignKey,
    Index,
    String,
    Text,
    UniqueConstraint,
)
from sqlalchemy.orm import Mapped, mapped_column

from app.core.db import Base, BusinessModel, IdMixin, TenantMixin, TimestampMixin


class BroadcastStatus(StrEnum):
    DRAFT = "draft"
    SCHEDULED = "scheduled"
    SENDING = "sending"
    DONE = "done"
    CANCELLED = "cancelled"


class RecipientStatus(StrEnum):
    PENDING = "pending"  # a delivery is queued or on its way
    SENT = "sent"
    FAILED = "failed"  # no channel took it
    NO_CHANNEL = "no_channel"  # nothing to reach the person by
    # The server stopped while the message was on its way: it may have arrived.
    UNCONFIRMED = "unconfirmed"
    CANCELLED = "cancelled"  # stopped, or the person may no longer be told


class Audience(StrEnum):
    ATHLETES = "athletes"
    FAMILY = "family"  # the parents of minors too


class Broadcast(BusinessModel, Base):
    __tablename__ = "broadcast"
    __table_args__ = (Index("ix_broadcast_status_scheduled", "status", "scheduled_at"),)
    # The text may be about money or health of people: the log says it changed.
    __audit_private__ = frozenset({"title", "text", "payload"})
    # The sending and its moments have entries of their own.
    __audit_exclude__ = frozenset(
        {"status", "confirmed", "sender_id", "started_at", "finished_at", "reason"}
    )

    title: Mapped[str] = mapped_column(String(150), default="")
    text: Mapped[str] = mapped_column(Text, default="")
    # What kind of message it is (:mod:`.message_types`) and that kind's own data.
    message_type: Mapped[str] = mapped_column(String(32), default="text")
    payload: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)
    # {"groups": [id], "athletes": [id], "tournaments": [id], "segments": [key]}
    selection: Mapped[dict[str, list[str]]] = mapped_column(JSON, default=dict)
    audience: Mapped[str] = mapped_column(String(16), default=Audience.FAMILY.value)
    # About money: a minor's message goes to the parents only.
    about_money: Mapped[bool] = mapped_column(Boolean, default=False)
    # In the order of preference: the first one a person has is used, the next ones are
    # the fallback.
    channels: Mapped[list[str]] = mapped_column(JSON, default=list)
    # What the date in the text says; empty: the club's day of sending.
    text_date: Mapped[date | None] = mapped_column(Date, nullable=True)
    status: Mapped[str] = mapped_column(String(16), default=BroadcastStatus.DRAFT.value)
    scheduled_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    # The athletes the sender saw on the last step: nobody is added after that.
    confirmed: Mapped[list[str]] = mapped_column(JSON, default=list)
    # Who confirmed (or retried) it: the sending goes by this person's rights.
    sender_id: Mapped[str | None] = mapped_column(
        String(26), ForeignKey("user.id", ondelete="SET NULL"), nullable=True
    )
    started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    # Why it was cancelled without a person's decision (``broadcast.reason.<reason>``).
    reason: Mapped[str | None] = mapped_column(String(32), nullable=True)


class BroadcastRecipient(IdMixin, TimestampMixin, TenantMixin, Base):
    """A person of a broadcast. No names or addresses: they are read from the cards."""

    __tablename__ = "broadcast_recipient"
    __table_args__ = (
        UniqueConstraint(
            "broadcast_id", "person_key", name="uq_broadcast_recipient_broadcast_id_person_key"
        ),
        Index("ix_broadcast_recipient_broadcast_status", "broadcast_id", "status"),
    )

    broadcast_id: Mapped[str] = mapped_column(
        String(26), ForeignKey("broadcast.id", ondelete="CASCADE")
    )
    # "u:<account>", "a:<athlete>", "p:<parent>", "c:<Telegram conversation>" or
    # "g:<athlete>" (the parents of an athlete the club knows nothing about).
    person_key: Mapped[str] = mapped_column(String(32))
    relation: Mapped[str] = mapped_column(String(8))  # self | parent
    user_id: Mapped[str | None] = mapped_column(String(26), nullable=True)
    athlete_ids: Mapped[list[str]] = mapped_column(JSON, default=list)
    channel: Mapped[str | None] = mapped_column(String(16), nullable=True)
    # The delivery in the notifications' queue that is current for this person.
    delivery_id: Mapped[str | None] = mapped_column(String(26), nullable=True, index=True)
    status: Mapped[str] = mapped_column(String(16), default=RecipientStatus.PENDING.value)
    sent_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
