"""Video lessons: links to a video on YouTube or Google Drive, put into sections and
addressed to the cabinets (everybody, a member club or a training group).

Nothing is uploaded to the club's disk: a lesson keeps the link only. A coach takes a
lesson or a section off (``is_active``); an administrator may delete it (soft).
"""

from __future__ import annotations

from datetime import datetime

from sqlalchemy import (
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

from app.core.db import Base, BusinessModel, IdMixin, TenantMixin, utcnow


class LessonSection(BusinessModel, Base):
    __tablename__ = "lesson_section"

    name: Mapped[str] = mapped_column(String(80))
    sort_order: Mapped[int] = mapped_column(Integer, default=0)
    # False: taken off; its lessons are not shown in the cabinets.
    is_active: Mapped[bool] = mapped_column(Boolean, default=True)


class Lesson(BusinessModel, Base):
    __tablename__ = "lesson"
    __table_args__ = (Index("ix_lesson_club_audience", "club_id", "audience", "audience_id"),)

    title: Mapped[str] = mapped_column(String(160))
    description: Mapped[str | None] = mapped_column(Text, nullable=True)
    # The canonical link (see app.modules.lessons.links): what the page opens.
    url: Mapped[str] = mapped_column(String(300))
    provider: Mapped[str] = mapped_column(String(16))  # youtube | drive
    ref: Mapped[str] = mapped_column(String(160))  # "video:<id>", "file:<id>"...
    section_id: Mapped[str | None] = mapped_column(
        String(26), ForeignKey("lesson_section.id", ondelete="SET NULL"), nullable=True, index=True
    )
    discipline_id: Mapped[str | None] = mapped_column(
        String(26), ForeignKey("discipline.id", ondelete="SET NULL"), nullable=True
    )
    level: Mapped[str | None] = mapped_column(String(16), nullable=True)  # see LEVELS
    duration_min: Mapped[int | None] = mapped_column(Integer, nullable=True)
    sort_order: Mapped[int] = mapped_column(Integer, default=0)
    # all | club | group, as the cabinet announcements
    audience: Mapped[str] = mapped_column(String(16), default="all")
    audience_id: Mapped[str | None] = mapped_column(String(26), nullable=True)
    is_active: Mapped[bool] = mapped_column(Boolean, default=True)


class LessonView(IdMixin, TenantMixin, Base):
    """The "watched" mark: an account marked the lesson as watched for one of its athletes. Kept
    so the cabinet shows the mark and the staff sees how many athletes watched a lesson
    (a number, not who). Removed when the person takes the mark back; goes with the
    lesson, the account or the athlete when those are removed for good. A lesson in the
    trash keeps its marks: they are there again when it is restored."""

    __tablename__ = "lesson_view"
    __table_args__ = (
        UniqueConstraint("lesson_id", "user_id", "athlete_id", name="uq_lesson_view"),
    )

    lesson_id: Mapped[str] = mapped_column(
        String(26), ForeignKey("lesson.id", ondelete="CASCADE"), index=True
    )
    user_id: Mapped[str] = mapped_column(String(26), ForeignKey("user.id", ondelete="CASCADE"))
    athlete_id: Mapped[str] = mapped_column(
        String(26), ForeignKey("athlete.id", ondelete="CASCADE"), index=True
    )
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
