"""Polls: a question sent with a broadcast and answered in the personal cabinet or in
Telegram.

An answer belongs to an **athlete**, whoever gave it (the athlete, a parent) and wherever
(the cabinet, Telegram): one per athlete and poll, kept by unique indexes.

A named poll keeps the answer itself (``PollAnswer``). An anonymous poll never links an
answer to a person anywhere: ``PollRecipient.answered`` says only that the vote is used,
``PollTally`` counts the votes, and neither has a moment or an author. So an anonymous vote
is final: nobody, the program included, knows which one to change.
"""

from __future__ import annotations

from datetime import date, datetime
from enum import StrEnum

from sqlalchemy import JSON, Boolean, Date, DateTime, ForeignKey, Index, Integer, String
from sqlalchemy.orm import Mapped, mapped_column

from app.core.db import Base, BusinessModel, IdMixin, TenantMixin


class PollKind(StrEnum):
    CUSTOM = "custom"  # the coach's own question and options
    # «Підтвердження участі»: fixed options, one choice, always named.
    TRAINING = "training"
    TOURNAMENT = "tournament"
    GATHERING = "gathering"


class PollStatus(StrEnum):
    OPEN = "open"
    CLOSED = "closed"


class PollChannel(StrEnum):
    CABINET = "cabinet"
    TELEGRAM = "telegram"


class Poll(BusinessModel, Base):
    __tablename__ = "poll"
    __table_args__ = (
        Index("ix_poll_status_closes", "status", "closes_at"),
        Index("ux_poll_broadcast", "broadcast_id", unique=True),
    )
    # As the text of the broadcast itself: it may be about money or health of people.
    __audit_private__ = frozenset({"question", "options", "subject"})

    # The broadcast that carries the poll: who may read it may read the results.
    broadcast_id: Mapped[str | None] = mapped_column(String(26), nullable=True)
    kind: Mapped[str] = mapped_column(String(16), default=PollKind.CUSTOM.value)
    # What a participation is confirmed for: "Kyiv Cup", and its day.
    subject: Mapped[str | None] = mapped_column(String(120), nullable=True)
    subject_on: Mapped[date | None] = mapped_column(Date, nullable=True)
    question: Mapped[str] = mapped_column(String(300))
    options: Mapped[list[str]] = mapped_column(JSON, default=list)
    multiple: Mapped[bool] = mapped_column(Boolean, default=False)
    anonymous: Mapped[bool] = mapped_column(Boolean, default=False)
    status: Mapped[str] = mapped_column(String(16), default=PollStatus.OPEN.value)
    closes_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    closed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class PollRecipient(IdMixin, TenantMixin, Base):
    """An athlete the poll is addressed to. Not audited and without moments: for an
    anonymous poll the change of ``answered`` must leave no trace of who and when."""

    __tablename__ = "poll_recipient"
    __table_args__ = (Index("ux_poll_recipient", "poll_id", "athlete_id", unique=True),)

    poll_id: Mapped[str] = mapped_column(String(26), ForeignKey("poll.id", ondelete="CASCADE"))
    athlete_id: Mapped[str] = mapped_column(
        String(26), ForeignKey("athlete.id", ondelete="CASCADE"), index=True
    )
    # Anonymous polls only: the athlete's vote is used.
    answered: Mapped[bool] = mapped_column(Boolean, default=False)


class PollAnswer(BusinessModel, Base):
    """The answer of an athlete to a named poll; the last one given counts."""

    __tablename__ = "poll_answer"
    __table_args__ = (Index("ux_poll_answer", "poll_id", "athlete_id", unique=True),)
    __audit_exclude__ = frozenset({"source_id"})

    poll_id: Mapped[str] = mapped_column(String(26), ForeignKey("poll.id", ondelete="CASCADE"))
    athlete_id: Mapped[str] = mapped_column(
        String(26), ForeignKey("athlete.id", ondelete="CASCADE"), index=True
    )
    # Positions in ``Poll.options``; empty: the vote was taken back in Telegram.
    choices: Mapped[list[int]] = mapped_column(JSON, default=list)
    channel: Mapped[str] = mapped_column(String(16))
    # The Telegram message (``PollMessage``) the answer came from.
    source_id: Mapped[str | None] = mapped_column(String(26), nullable=True)


class PollTally(IdMixin, TenantMixin, Base):
    """Votes of an anonymous poll: a number per option and channel, nothing else.
    ``position`` -1 counts the people who voted (they may choose several options)."""

    __tablename__ = "poll_tally"
    __table_args__ = (Index("ux_poll_tally", "poll_id", "channel", "position", unique=True),)

    poll_id: Mapped[str] = mapped_column(String(26), ForeignKey("poll.id", ondelete="CASCADE"))
    channel: Mapped[str] = mapped_column(String(16))
    position: Mapped[int] = mapped_column(Integer)
    votes: Mapped[int] = mapped_column(Integer, default=0)


class PollMessage(IdMixin, TenantMixin, Base):
    """A message in Telegram that carries the poll for one athlete to one private chat."""

    __tablename__ = "poll_message"
    __table_args__ = (
        Index("ux_poll_message", "poll_id", "athlete_id", "chat_id", unique=True),
        Index("ux_poll_message_tg_poll", "tg_poll_id", unique=True),
        Index("ix_poll_message_live", "live"),
    )

    poll_id: Mapped[str] = mapped_column(String(26), ForeignKey("poll.id", ondelete="CASCADE"))
    athlete_id: Mapped[str] = mapped_column(
        String(26), ForeignKey("athlete.id", ondelete="CASCADE"), index=True
    )
    chat_id: Mapped[str] = mapped_column(String(32))
    # Empty: not sent yet, or (``live`` is false) it could not be.
    message_id: Mapped[int | None] = mapped_column(Integer, nullable=True)
    # Telegram's own identifier of a native poll; empty for a message with buttons.
    tg_poll_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    # The call of Telegram has begun and its answer is not known (yet, or for good): the
    # poll may be in the chat, so a native one is not sent again.
    unconfirmed: Mapped[bool] = mapped_column(Boolean, default=False)
    # Telegram closes the native poll itself at the deadline (it was near enough).
    self_closing: Mapped[bool] = mapped_column(Boolean, default=False)
    # Still open for answers in Telegram: the job closes it with the poll.
    live: Mapped[bool] = mapped_column(Boolean, default=True)
    attempts: Mapped[int] = mapped_column(Integer, default=0)
