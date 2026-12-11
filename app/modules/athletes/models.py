"""Athletes module tables."""

from __future__ import annotations

from datetime import date
from decimal import Decimal
from enum import StrEnum

from sqlalchemy import (
    Boolean,
    Column,
    Date,
    ForeignKey,
    Index,
    Integer,
    Numeric,
    String,
    Table,
    Text,
)
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.core.db import Base, BusinessModel


class AthleteStatus(StrEnum):
    ACTIVE = "active"
    PAUSED = "paused"
    LEFT = "left"


class Sex(StrEnum):
    MALE = "male"
    FEMALE = "female"


class Attire(StrEnum):
    GI = "gi"
    NOGI = "nogi"


athlete_discipline = Table(
    "athlete_discipline",
    Base.metadata,
    Column(
        "athlete_id", String(26), ForeignKey("athlete.id", ondelete="CASCADE"), primary_key=True
    ),
    Column(
        "discipline_id",
        String(26),
        ForeignKey("discipline.id", ondelete="RESTRICT"),
        primary_key=True,
        index=True,
    ),
)


class Discipline(BusinessModel, Base):
    """Per-club reference data. Jiu-jitsu is always split into Gi and No-Gi entries."""

    __tablename__ = "discipline"

    name: Mapped[str] = mapped_column(String(100))
    # Stable code of a built-in discipline (mma, grappling, bjj_gi, bjj_nogi); NULL for
    # admin-added ones. Other modules (e.g. rank scales) look disciplines up by code.
    code: Mapped[str | None] = mapped_column(String(32), nullable=True)
    attire: Mapped[str | None] = mapped_column(String(8), nullable=True)
    color: Mapped[str] = mapped_column(String(16), default="slate")
    sort_order: Mapped[int] = mapped_column(Integer, default=100)
    is_active: Mapped[bool] = mapped_column(Boolean, default=True)


class Athlete(BusinessModel, Base):
    __tablename__ = "athlete"
    # Derived search helpers are not business data.
    __audit_exclude__ = frozenset({"search_text", "sort_name", "photo_thumb_key"})
    __table_args__ = (
        Index("ix_athlete_club_sort", "club_id", "sort_name"),
        Index("ix_athlete_club_status", "club_id", "status"),
    )

    first_name: Mapped[str] = mapped_column(String(100))
    last_name: Mapped[str] = mapped_column(String(100))
    patronymic: Mapped[str | None] = mapped_column(String(100), nullable=True)
    nickname: Mapped[str | None] = mapped_column(String(100), nullable=True)
    birth_date: Mapped[date] = mapped_column(Date)
    sex: Mapped[str | None] = mapped_column(String(8), nullable=True)
    status: Mapped[str] = mapped_column(String(16), default=AthleteStatus.ACTIVE.value)
    joined_date: Mapped[date | None] = mapped_column(Date, nullable=True)
    weight_class_target: Mapped[str | None] = mapped_column(String(32), nullable=True)

    phone: Mapped[str | None] = mapped_column(String(32), nullable=True)  # E.164
    email: Mapped[str | None] = mapped_column(String(254), nullable=True)
    address: Mapped[str | None] = mapped_column(String(500), nullable=True)
    emergency_name: Mapped[str | None] = mapped_column(String(200), nullable=True)
    emergency_relationship: Mapped[str | None] = mapped_column(String(100), nullable=True)
    emergency_phone: Mapped[str | None] = mapped_column(String(32), nullable=True)

    notes: Mapped[str | None] = mapped_column(Text, nullable=True)

    consent_given: Mapped[bool] = mapped_column(Boolean, default=False)
    consent_date: Mapped[date | None] = mapped_column(Date, nullable=True)
    consent_doc_key: Mapped[str | None] = mapped_column(String(255), nullable=True)

    photo_key: Mapped[str | None] = mapped_column(String(255), nullable=True)
    photo_thumb_key: Mapped[str | None] = mapped_column(String(255), nullable=True)

    # Cache of the latest weight entry (kept in sync by the service).
    current_weight_kg: Mapped[Decimal | None] = mapped_column(Numeric(5, 1), nullable=True)

    # Case-folded helpers: SQLite's LIKE/ORDER BY don't fold Cyrillic.
    search_text: Mapped[str] = mapped_column(String(800), default="")
    sort_name: Mapped[str] = mapped_column(String(300), default="")

    disciplines: Mapped[list[Discipline]] = relationship(
        secondary=athlete_discipline, lazy="selectin", order_by="Discipline.sort_order"
    )

    @property
    def full_name(self) -> str:
        return " ".join(p for p in (self.last_name, self.first_name, self.patronymic) if p)

    @property
    def short_name(self) -> str:
        return f"{self.last_name} {self.first_name}"

    @property
    def initials(self) -> str:
        return (self.first_name[:1] + self.last_name[:1]).upper()


class WeightEntry(BusinessModel, Base):
    __tablename__ = "athlete_weight"
    __table_args__ = (Index("ix_athlete_weight_athlete_date", "athlete_id", "measured_on"),)

    athlete_id: Mapped[str] = mapped_column(
        String(26), ForeignKey("athlete.id", ondelete="CASCADE")
    )
    measured_on: Mapped[date] = mapped_column(Date)
    weight_kg: Mapped[Decimal] = mapped_column(Numeric(5, 1))
    note: Mapped[str | None] = mapped_column(String(500), nullable=True)
