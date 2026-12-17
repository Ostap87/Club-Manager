"""Sport reference data (federations, rank scales, weight categories) and athletes'
federation memberships. All rows are per club: data, not code."""

from __future__ import annotations

from datetime import date
from decimal import Decimal
from enum import StrEnum

from sqlalchemy import Boolean, Date, ForeignKey, Integer, Numeric, String, Text
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.core.db import Base, BusinessModel


class FederationScope(StrEnum):
    INTERNATIONAL = "international"
    NATIONAL = "national"


class Federation(BusinessModel, Base):
    __tablename__ = "federation"

    code: Mapped[str | None] = mapped_column(String(40))  # built-in seed key
    name: Mapped[str] = mapped_column(String(200))
    short_name: Mapped[str] = mapped_column(String(40))
    scope: Mapped[str] = mapped_column(String(16), default=FederationScope.NATIONAL.value)
    # Comma-separated discipline codes (bjj_gi,bjj_nogi...); empty = any discipline.
    disciplines: Mapped[str] = mapped_column(String(300), default="")
    # Comma-separated rank scales (bjj,bjj_kids,sport...); empty = every scale.
    rank_scales: Mapped[str | None] = mapped_column(String(200))
    url: Mapped[str | None] = mapped_column(String(300))
    notes: Mapped[str | None] = mapped_column(Text)
    is_active: Mapped[bool] = mapped_column(Boolean, default=True)
    sort_order: Mapped[int] = mapped_column(Integer, default=100)

    @property
    def discipline_codes(self) -> list[str]:
        return [c for c in self.disciplines.split(",") if c]

    @property
    def scale_keys(self) -> list[str]:
        return [s for s in (self.rank_scales or "").split(",") if s]


class Rank(BusinessModel, Base):
    """One step of a rank scale: a BJJ belt, a kids belt or a sport rank (розряд)."""

    __tablename__ = "sport_rank"

    scale: Mapped[str] = mapped_column(String(32), index=True)  # bjj, bjj_kids, sport...
    code: Mapped[str | None] = mapped_column(String(40))
    name: Mapped[str] = mapped_column(String(100))
    short_name: Mapped[str | None] = mapped_column(String(20))
    color: Mapped[str] = mapped_column(String(16), default="slate")
    max_stripes: Mapped[int] = mapped_column(Integer, default=0)
    sort_order: Mapped[int] = mapped_column(Integer, default=100)
    is_active: Mapped[bool] = mapped_column(Boolean, default=True)

    @property
    def label(self) -> str:
        return self.short_name or self.name


class WeightCategory(BusinessModel, Base):
    __tablename__ = "weight_category"

    discipline_id: Mapped[str | None] = mapped_column(
        String(26), ForeignKey("discipline.id", ondelete="SET NULL"), index=True
    )
    federation_id: Mapped[str | None] = mapped_column(
        String(26), ForeignKey("federation.id", ondelete="SET NULL"), index=True
    )
    name: Mapped[str] = mapped_column(String(60))
    sex: Mapped[str | None] = mapped_column(String(10))
    age_group: Mapped[str | None] = mapped_column(String(60))
    attire: Mapped[str | None] = mapped_column(String(8))
    min_kg: Mapped[Decimal | None] = mapped_column(Numeric(5, 1))
    max_kg: Mapped[Decimal | None] = mapped_column(Numeric(5, 1))
    sort_order: Mapped[int] = mapped_column(Integer, default=100)
    is_active: Mapped[bool] = mapped_column(Boolean, default=True)

    discipline = relationship("Discipline", lazy="joined")
    federation = relationship("Federation", lazy="joined")


class FederationMembership(BusinessModel, Base):
    """An athlete's membership in a federation for one season, with the annual fee."""

    __tablename__ = "federation_membership"

    athlete_id: Mapped[str] = mapped_column(
        String(26), ForeignKey("athlete.id", ondelete="CASCADE"), index=True
    )
    federation_id: Mapped[str] = mapped_column(
        String(26), ForeignKey("federation.id", ondelete="RESTRICT"), index=True
    )
    season: Mapped[int] = mapped_column(Integer)
    member_number: Mapped[str | None] = mapped_column(String(40))
    fee_paid: Mapped[bool] = mapped_column(Boolean, default=False)
    fee_paid_on: Mapped[date | None] = mapped_column(Date)
    fee_amount: Mapped[Decimal | None] = mapped_column(Numeric(10, 2))
    valid_until: Mapped[date | None] = mapped_column(Date)
    notes: Mapped[str | None] = mapped_column(String(1000))
    discipline_id: Mapped[str | None] = mapped_column(
        String(26), ForeignKey("discipline.id", ondelete="SET NULL"), index=True
    )
    weight_category_id: Mapped[str | None] = mapped_column(
        String(26), ForeignKey("weight_category.id", ondelete="SET NULL"), index=True
    )

    federation = relationship("Federation", lazy="joined")
    discipline = relationship("Discipline", lazy="joined")
    weight_category = relationship("WeightCategory", lazy="joined")
