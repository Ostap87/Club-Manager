"""Private trainings: a coach with one or several athletes outside the groups. What a
training writes off a membership is never stored here: a held one is a visit
(``athlete.training_visits``) and the membership module counts it every time."""

from __future__ import annotations

from datetime import date
from enum import StrEnum

from sqlalchemy import Boolean, Date, ForeignKey, Index, Integer, String, Text, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.core.db import Base, BusinessModel


class TrainingStatus(StrEnum):
    PLANNED = "planned"
    HELD = "held"
    CANCELLED = "cancelled"


class PrivateTraining(BusinessModel, Base):
    __tablename__ = "private_training"
    __table_args__ = (Index("ix_private_training_coach_day", "coach_user_id", "held_on"),)
    # Free text about people.
    __audit_private__ = frozenset({"note"})

    coach_user_id: Mapped[str | None] = mapped_column(
        String(26), ForeignKey("user.id", ondelete="SET NULL"), nullable=True
    )
    discipline_id: Mapped[str | None] = mapped_column(
        String(26), ForeignKey("discipline.id", ondelete="SET NULL"), nullable=True
    )
    held_on: Mapped[date] = mapped_column(Date, index=True)
    # "HH:MM" text, as the slots of the groups: portable, sortable, readable in the log.
    starts_at: Mapped[str] = mapped_column(String(5))
    duration_min: Mapped[int] = mapped_column(Integer)
    place: Mapped[str | None] = mapped_column(String(120), nullable=True)
    note: Mapped[str | None] = mapped_column(Text, nullable=True)
    status: Mapped[str] = mapped_column(String(16), default=TrainingStatus.PLANNED.value)

    participants: Mapped[list[PrivateTrainingAthlete]] = relationship(
        back_populates="training", lazy="selectin", order_by="PrivateTrainingAthlete.created_at"
    )

    @property
    def ends_at(self) -> str:
        hour, minute = (int(x) for x in self.starts_at.split(":"))
        end = (hour * 60 + minute + self.duration_min) % (24 * 60)
        return f"{end // 60:02d}:{end % 60:02d}"


class PrivateTrainingAthlete(BusinessModel, Base):
    """An athlete of a private training. Taken off the training, the row stays with
    ``takes_part`` off: nothing is deleted, and the same row comes back."""

    __tablename__ = "private_training_athlete"
    __table_args__ = (UniqueConstraint("training_id", "athlete_id"),)

    training_id: Mapped[str] = mapped_column(
        String(26), ForeignKey("private_training.id", ondelete="CASCADE")
    )
    athlete_id: Mapped[str] = mapped_column(
        String(26), ForeignKey("athlete.id", ondelete="CASCADE"), index=True
    )
    takes_part: Mapped[bool] = mapped_column(Boolean, default=True)

    training: Mapped[PrivateTraining] = relationship(back_populates="participants")
