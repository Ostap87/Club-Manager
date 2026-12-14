"""Regalia: rank awards (BJJ belts with stripes, sport ranks / розряди) and titles.

A promotion is a new :class:`RankAward` row, so the history is kept: a new stripe is a
row with the same belt and ``stripes + 1``. The current rank per group (BJJ belts, or
sport rank per discipline) is the latest award; the belt date is the first award of
that belt, the stripe date the latest one.
"""

from __future__ import annotations

from datetime import date
from enum import StrEnum

from sqlalchemy import Date, ForeignKey, Index, Integer, String, text
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.core.db import Base, BusinessModel


class TitleKind(StrEnum):
    TITLE = "title"
    OTHER = "other"


class RankAward(BusinessModel, Base):
    __tablename__ = "rank_award"

    athlete_id: Mapped[str] = mapped_column(
        String(26), ForeignKey("athlete.id", ondelete="CASCADE"), index=True
    )
    rank_id: Mapped[str] = mapped_column(
        String(26), ForeignKey("sport_rank.id", ondelete="RESTRICT"), index=True
    )
    discipline_id: Mapped[str | None] = mapped_column(
        String(26), ForeignKey("discipline.id", ondelete="SET NULL"), index=True
    )
    federation_id: Mapped[str | None] = mapped_column(
        String(26), ForeignKey("federation.id", ondelete="SET NULL"), index=True
    )
    stripes: Mapped[int] = mapped_column(Integer, default=0)
    awarded_on: Mapped[date] = mapped_column(Date, index=True)
    awarded_by: Mapped[str | None] = mapped_column(String(120))
    certificate_no: Mapped[str | None] = mapped_column(String(60))
    notes: Mapped[str | None] = mapped_column(String(1000))

    rank = relationship("Rank", lazy="joined")
    discipline = relationship("Discipline", lazy="joined")
    federation = relationship("Federation", lazy="joined")


class Title(BusinessModel, Base):
    """A title or other achievement (champion of Ukraine, best technique award...)."""

    __tablename__ = "athlete_title"

    athlete_id: Mapped[str] = mapped_column(
        String(26), ForeignKey("athlete.id", ondelete="CASCADE"), index=True
    )
    kind: Mapped[str] = mapped_column(String(16), default=TitleKind.TITLE.value)
    name: Mapped[str] = mapped_column(String(200))
    discipline_id: Mapped[str | None] = mapped_column(
        String(26), ForeignKey("discipline.id", ondelete="SET NULL"), index=True
    )
    awarded_on: Mapped[date | None] = mapped_column(Date)
    issuer: Mapped[str | None] = mapped_column(String(200))
    notes: Mapped[str | None] = mapped_column(String(1000))

    discipline = relationship("Discipline", lazy="joined")


class GradingRule(BusinessModel, Base):
    """What the coach expects before a promotion: months and attended trainings.

    The row without a rank holds the common rule (next stripe, next belt). A row of a
    belt holds that belt's own time before the next belt; an empty value falls back to
    the common rule. One live row per rank and one common row per club."""

    __tablename__ = "grading_rule"
    __table_args__ = (
        Index(
            "ux_grading_rule_rank",
            "club_id",
            "rank_id",
            unique=True,
            sqlite_where=text("deleted_at IS NULL"),
            postgresql_where=text("deleted_at IS NULL"),
        ),
        # NULLs are distinct in a unique index, so the common row needs its own.
        Index(
            "ux_grading_rule_common",
            "club_id",
            unique=True,
            sqlite_where=text("rank_id IS NULL AND deleted_at IS NULL"),
            postgresql_where=text("rank_id IS NULL AND deleted_at IS NULL"),
        ),
    )

    rank_id: Mapped[str | None] = mapped_column(
        String(26), ForeignKey("sport_rank.id", ondelete="CASCADE"), index=True
    )
    stripe_months: Mapped[int | None] = mapped_column(Integer)
    stripe_trainings: Mapped[int | None] = mapped_column(Integer)
    belt_months: Mapped[int | None] = mapped_column(Integer)
    belt_trainings: Mapped[int | None] = mapped_column(Integer)
