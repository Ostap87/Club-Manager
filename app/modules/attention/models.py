"""What a person postponed or marked as solved on the page «Потребує уваги», and which
problems of the program itself its owner was told about.

The items themselves are never stored: every source computes them from its own records
(``app/core/attention.py``). A mark only remembers one person's decision about one item
as it was then. It is kept for good and changes its state; nothing here is deleted.
A trouble remembers what the last notice said, not the problem (:mod:`.troubles`).
"""

from __future__ import annotations

from datetime import date, datetime
from enum import StrEnum

from sqlalchemy import Boolean, Date, DateTime, ForeignKey, String, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column

from app.core.db import Base, BusinessModel, IdMixin, TimestampMixin


class MarkState(StrEnum):
    SNOOZED = "snoozed"  # aside until ``until``
    RESOLVED = "resolved"  # aside while the cause stays what it was
    CLEARED = "cleared"  # no longer in force: taken back, or the cause has changed


class AttentionMark(BusinessModel, Base):
    __tablename__ = "attention_mark"
    __table_args__ = (UniqueConstraint("club_id", "user_id", "source", "item"),)
    # A fingerprint: it says nothing to a reader of the change log.
    __audit_exclude__ = frozenset({"occurrence"})

    # Whose decision it is: a mark never hides an item from anybody else.
    user_id: Mapped[str] = mapped_column(
        String(26), ForeignKey("user.id", ondelete="CASCADE"), index=True
    )
    # ``AttentionSource.key`` and ``AttentionItem.key``.
    source: Mapped[str] = mapped_column(String(64))
    item: Mapped[str] = mapped_column(String(120))
    # The fingerprint of ``AttentionItem.occurrence`` the decision was about.
    occurrence: Mapped[str] = mapped_column(String(32))
    state: Mapped[str] = mapped_column(String(16))
    # The day a postponed item is shown again.
    until: Mapped[date | None] = mapped_column(Date, nullable=True)


class AttentionTrouble(IdMixin, TimestampMixin, Base):
    """A problem of the program itself, for the notices about it. The program's own notes:
    no person changes them and there is nothing about a person in them."""

    __tablename__ = "attention_trouble"
    __table_args__ = (UniqueConstraint("club_id", "source", "item"),)

    club_id: Mapped[str] = mapped_column(String(26), ForeignKey("club.id", ondelete="CASCADE"))
    source: Mapped[str] = mapped_column(String(64))
    item: Mapped[str] = mapped_column(String(120))
    # The words of the item, for the notice that it is over.
    subject: Mapped[str] = mapped_column(String(200))
    title: Mapped[str] = mapped_column(String(200))
    since: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    # Of the whole program, not of the club: one row for all clubs, in the one that tells it.
    installation: Mapped[bool] = mapped_column(Boolean, default=False)
    # Not seen since; ``ended_at``: for long enough to be over.
    gone_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    ended_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    # Whether its owner knows of it, also that it became urgent; ``told_at``: the last notice
    # that it began.
    told: Mapped[bool] = mapped_column(Boolean, default=False)
    told_urgent: Mapped[bool] = mapped_column(Boolean, default=False)
    told_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
