"""Membership tables: plans (price list), memberships of athletes, their payments and
their freeze periods."""

from __future__ import annotations

from datetime import date
from decimal import Decimal
from enum import StrEnum

from sqlalchemy import Boolean, Date, ForeignKey, Index, Integer, Numeric, String
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.core.db import Base, BusinessModel


class PaymentMethod(StrEnum):
    CASH = "cash"
    CARD = "card"
    TRANSFER = "transfer"
    OTHER = "other"


class MembershipPlan(BusinessModel, Base):
    __tablename__ = "membership_plan"

    name: Mapped[str] = mapped_column(String(120))
    price: Mapped[Decimal] = mapped_column(Numeric(10, 2))
    currency: Mapped[str] = mapped_column(String(3), default="UAH")
    duration_months: Mapped[int | None] = mapped_column(Integer, nullable=True)
    sessions_count: Mapped[int | None] = mapped_column(Integer, nullable=True)
    # A held private training is charged to memberships of this plan. Not copied to the
    # memberships: switching it counts for those already issued too.
    counts_private: Mapped[bool] = mapped_column(Boolean, default=False)
    is_active: Mapped[bool] = mapped_column(Boolean, default=True)
    sort_order: Mapped[int] = mapped_column(Integer, default=100)


class Membership(BusinessModel, Base):
    __tablename__ = "membership"
    __table_args__ = (Index("ix_membership_athlete_end", "athlete_id", "end_date"),)
    __audit_exclude__ = frozenset({"expiring_told"})

    athlete_id: Mapped[str] = mapped_column(
        String(26), ForeignKey("athlete.id", ondelete="CASCADE")
    )
    plan_id: Mapped[str] = mapped_column(
        String(26), ForeignKey("membership_plan.id", ondelete="RESTRICT"), index=True
    )
    start_date: Mapped[date] = mapped_column(Date)
    end_date: Mapped[date] = mapped_column(Date)
    price: Mapped[Decimal] = mapped_column(Numeric(10, 2))
    currency: Mapped[str] = mapped_column(String(3), default="UAH")
    # The number of trainings this membership is for: copied from the plan when it is
    # issued (a snapshot, like the price) and editable here; None: by time only. How many
    # of them are used is never stored: it is counted from the attendance marks every
    # time (``membership.trainings``). ``sessions_before`` are the trainings used before
    # the club started to count them here.
    sessions_total: Mapped[int | None] = mapped_column(Integer, nullable=True)
    sessions_before: Mapped[int] = mapped_column(Integer, default=0)
    note: Mapped[str | None] = mapped_column(String(500), nullable=True)
    # The last day the daily ``MembershipExpiring`` event was published for
    # (``membership.jobs``): a freeze can move the last day or bring the day of the
    # event back, and the event still goes out once per membership and last day.
    # Housekeeping of the job: not in the audit log, the API or the forms.
    expiring_told: Mapped[date | None] = mapped_column(Date, nullable=True)

    plan: Mapped[MembershipPlan] = relationship(lazy="selectin")
    payments: Mapped[list[Payment]] = relationship(
        back_populates="membership", lazy="selectin", order_by="Payment.paid_on"
    )
    # Every period, the deleted ones too: read them through ``domain.spans`` or
    # ``freezes.live``. ``end_date`` above stays the date that was entered; how far the
    # periods move it is computed (``domain.ends_on``), never stored.
    freezes: Mapped[list[MembershipFreeze]] = relationship(
        back_populates="membership", lazy="selectin", order_by="MembershipFreeze.start_date"
    )


class Payment(BusinessModel, Base):
    __tablename__ = "membership_payment"
    __table_args__ = (Index("ix_membership_payment_athlete_date", "athlete_id", "paid_on"),)

    membership_id: Mapped[str] = mapped_column(
        String(26), ForeignKey("membership.id", ondelete="CASCADE"), index=True
    )
    athlete_id: Mapped[str] = mapped_column(
        String(26), ForeignKey("athlete.id", ondelete="CASCADE")
    )
    paid_on: Mapped[date] = mapped_column(Date)
    amount: Mapped[Decimal] = mapped_column(Numeric(10, 2))
    method: Mapped[str] = mapped_column(String(16), default=PaymentMethod.CASH.value)
    note: Mapped[str | None] = mapped_column(String(300), nullable=True)

    membership: Mapped[Membership] = relationship(back_populates="payments")


class MembershipFreeze(BusinessModel, Base):
    """A period in which a membership is frozen: its days are not days of the term (the
    membership is valid that many days longer) and no training of those days is charged
    to it. ``end_date`` is the last frozen day; None: frozen until somebody ends it.
    The periods of one membership never overlap, so at most one is open."""

    __tablename__ = "membership_freeze"
    __table_args__ = (Index("ix_membership_freeze_membership", "membership_id", "start_date"),)

    membership_id: Mapped[str] = mapped_column(
        String(26), ForeignKey("membership.id", ondelete="CASCADE")
    )
    start_date: Mapped[date] = mapped_column(Date)
    end_date: Mapped[date | None] = mapped_column(Date, nullable=True)
    reason: Mapped[str | None] = mapped_column(String(300), nullable=True)

    membership: Mapped[Membership] = relationship(back_populates="freezes")
