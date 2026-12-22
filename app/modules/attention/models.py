"""What a person postponed or marked as solved on the page «Потребує уваги».

The items themselves are never stored: every source computes them from its own records
(``app/core/attention.py``). A mark only remembers one person's decision about one item
as it was then. It is kept for good and changes its state; nothing here is deleted.
"""

from __future__ import annotations

from datetime import date
from enum import StrEnum

from sqlalchemy import Date, ForeignKey, String, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column

from app.core.db import Base, BusinessModel


class MarkState(StrEnum):
    SNOOZED = "snoozed"  # aside until ``until``
    RESOLVED = "resolved"  # aside while the cause stays what it was
    CLEARED = "cleared"  # no longer in force: taken back, or the cause has changed


class AttentionMark(BusinessModel, Base):
    __tablename__ = "attention_mark"
    __table_args__ = (UniqueConstraint("club_id", "user_id", "source", "item_key"),)
    # A fingerprint: it says nothing to a reader of the change log.
    __audit_exclude__ = frozenset({"occurrence"})

    # Whose decision it is: a mark never hides an item from anybody else.
    user_id: Mapped[str] = mapped_column(
        String(26), ForeignKey("user.id", ondelete="CASCADE"), index=True
    )
    # ``AttentionSource.key`` and ``AttentionItem.key``.
    source: Mapped[str] = mapped_column(String(64))
    item_key: Mapped[str] = mapped_column(String(120))
    # The fingerprint of ``AttentionItem.occurrence`` the decision was about.
    occurrence: Mapped[str] = mapped_column(String(32))
    state: Mapped[str] = mapped_column(String(16))
    # The day a postponed item is shown again.
    until: Mapped[date | None] = mapped_column(Date, nullable=True)
