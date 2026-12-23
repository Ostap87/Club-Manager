"""An athlete (or a parent) says beforehand that the athlete will not come."""

from __future__ import annotations

from datetime import date, datetime

from sqlalchemy import Date, DateTime, ForeignKey, Index, String, text
from sqlalchemy.orm import Mapped, mapped_column

from app.core.db import Base, BusinessModel

_LIVE = "withdrawn_at IS NULL AND deleted_at IS NULL"


class Absence(BusinessModel, Base):
    """One notice: about one training (``training`` is the slot of the schedule,
    ``first_on`` its day and ``starts_at`` its hour by the schedule: they stay when the
    training is moved, and the notice follows it, ``service.with_trainings``) or about
    every training from ``first_on`` to ``last_on`` (``training`` is empty). A notice is
    never deleted: it is withdrawn, and a training that had begun by then keeps it. It
    marks nobody: the marks are the coach's."""

    __tablename__ = "absence_notice"
    __table_args__ = (
        Index(
            "ux_absence_notice_live",
            "athlete_id",
            "training",
            "first_on",
            "last_on",
            unique=True,
            sqlite_where=text(_LIVE),
            postgresql_where=text(_LIVE),
        ),
        Index("ix_absence_notice_days", "club_id", "first_on", "last_on"),
    )
    # Free text about a person, and an illness is health data.
    __audit_private__ = frozenset({"reason", "note"})

    athlete_id: Mapped[str] = mapped_column(
        String(26), ForeignKey("athlete.id", ondelete="CASCADE"), index=True
    )
    # Of a notice about one training. A group removed for good leaves the notice behind.
    group_id: Mapped[str | None] = mapped_column(
        String(26), ForeignKey("training_group.id", ondelete="SET NULL"), nullable=True
    )
    # The id of the weekly slot, kept as text: the notice outlives the slot.
    training: Mapped[str] = mapped_column(String(26), default="")
    starts_at: Mapped[str | None] = mapped_column(String(5), nullable=True)
    first_on: Mapped[date] = mapped_column(Date)
    last_on: Mapped[date] = mapped_column(Date)
    reason: Mapped[str] = mapped_column(String(16))
    note: Mapped[str | None] = mapped_column(String(300), nullable=True)
    # Kept as written: the account may be renamed or removed later.
    author_name: Mapped[str] = mapped_column(String(200), default="")
    withdrawn_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)

    @property
    def days(self) -> bool:
        """About several days, not one training."""
        return not self.training
