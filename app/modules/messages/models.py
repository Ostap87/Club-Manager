"""Messages between the club and the people in the personal cabinets.

A thread belongs to an athlete: the staff who work with the athlete on one side, the
accounts that have the athlete's cabinet (the athlete, the parents) on the other.
An announcement is one text for many cabinets: the whole club, a member club, or a
training group (while the groups module is on).
"""

from __future__ import annotations

from sqlalchemy import Boolean, ForeignKey, Index, String, Text
from sqlalchemy.orm import Mapped, mapped_column

from app.core.db import Base, BusinessModel


class CabinetMessage(BusinessModel, Base):
    __tablename__ = "cabinet_message"
    __table_args__ = (Index("ix_cabinet_message_thread", "club_id", "athlete_id", "created_at"),)
    # The audit trail says who wrote to whom and when, not what.
    __audit_exclude__ = frozenset({"body"})

    athlete_id: Mapped[str] = mapped_column(
        String(26), ForeignKey("athlete.id", ondelete="CASCADE"), index=True
    )
    author_user_id: Mapped[str | None] = mapped_column(
        String(26), ForeignKey("user.id", ondelete="SET NULL"), nullable=True
    )
    # Kept as written: the account may be renamed or removed later.
    author_name: Mapped[str] = mapped_column(String(200), default="")
    # True: written by the club (a coach, an administrator); False: from the cabinet.
    from_staff: Mapped[bool] = mapped_column(Boolean, default=False)
    body: Mapped[str] = mapped_column(Text)


class CabinetAnnouncement(BusinessModel, Base):
    __tablename__ = "cabinet_announcement"

    title: Mapped[str] = mapped_column(String(160))
    body: Mapped[str] = mapped_column(Text)
    # all | club | group
    audience: Mapped[str] = mapped_column(String(16), default="all")
    audience_id: Mapped[str | None] = mapped_column(String(26), nullable=True)
    author_name: Mapped[str] = mapped_column(String(200), default="")
    # False: taken down (not deleted); the cabinets do not show it any more.
    is_active: Mapped[bool] = mapped_column(Boolean, default=True)
