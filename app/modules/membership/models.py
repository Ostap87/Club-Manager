"""Membership tables: plans (price list), memberships of athletes, their payments and
their freeze periods, the discount rules, the families and groups joined by hand, and the
details people pay the club by."""

from __future__ import annotations

from datetime import date, datetime
from decimal import Decimal
from enum import StrEnum
from typing import Any

from sqlalchemy import (
    JSON,
    Boolean,
    Date,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    Numeric,
    String,
    text,
)
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.core.db import Base, BusinessModel


class PaymentMethod(StrEnum):
    CASH = "cash"
    CARD = "card"
    TRANSFER = "transfer"
    OTHER = "other"


def _undiscounted(context: Any) -> Decimal:
    """A membership stored without ``base_price`` has no discount: its base is its price."""
    price: Decimal = context.get_current_parameters()["price"]
    return price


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
    # What the athlete owes: every debt, report and summary goes by it. It is always
    # ``base_price - discount_amount``.
    price: Mapped[Decimal] = mapped_column(Numeric(10, 2))
    # The discount as it was given when the membership was issued (a snapshot: a rule
    # changed or deleted later does not touch it). ``discount_percent`` is None for a
    # fixed sum; ``discount_people`` is how many people the rule counted.
    base_price: Mapped[Decimal] = mapped_column(Numeric(10, 2), default=_undiscounted)
    discount_amount: Mapped[Decimal] = mapped_column(Numeric(10, 2), default=Decimal("0"))
    discount_name: Mapped[str | None] = mapped_column(String(120), nullable=True)
    discount_percent: Mapped[Decimal | None] = mapped_column(Numeric(5, 2), nullable=True)
    discount_people: Mapped[int | None] = mapped_column(Integer, nullable=True)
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


class DiscountBasis(StrEnum):
    FAMILY = "family"  # the people of one family (parents' contacts, or joined by hand)
    GROUP = "group"  # the people of a group an administrator joined by hand


class DiscountKind(StrEnum):
    PERCENT = "percent"
    AMOUNT = "amount"


class DiscountRule(BusinessModel, Base):
    """A discount offered when a membership is issued (``membership.discounts``)."""

    __tablename__ = "membership_discount_rule"

    name: Mapped[str] = mapped_column(String(120))
    basis: Mapped[str] = mapped_column(String(16), default=DiscountBasis.FAMILY.value)
    min_people: Mapped[int] = mapped_column(Integer, default=2)
    kind: Mapped[str] = mapped_column(String(16), default=DiscountKind.PERCENT.value)
    # Percent, or a sum in ``currency`` (a sum applies to plans of that currency only).
    value: Mapped[Decimal] = mapped_column(Numeric(10, 2))
    currency: Mapped[str] = mapped_column(String(3), default="UAH")
    # Ids of the plans it applies to; empty: every plan. A plan deleted later stays in
    # the list, so a rule for one plan never turns into a rule for all.
    plan_ids: Mapped[list[str]] = mapped_column(JSON, default=list)
    # The first and the last day a membership may start on; None: no limit.
    starts_on: Mapped[date | None] = mapped_column(Date, nullable=True)
    ends_on: Mapped[date | None] = mapped_column(Date, nullable=True)
    is_active: Mapped[bool] = mapped_column(Boolean, default=True)


class DiscountGroup(BusinessModel, Base):
    """People an administrator joined by hand: a family the parents' contacts do not
    show, or a group (friends who train together). With a ``percent``: the discount given
    to one family (:mod:`app.modules.membership.family_discount`); it joins nobody."""

    __tablename__ = "membership_discount_group"
    __audit_exclude__ = frozenset({"decided_at"})  # the moment of the entry itself

    name: Mapped[str] = mapped_column(String(120))
    basis: Mapped[str] = mapped_column(String(16), default=DiscountBasis.FAMILY.value)
    percent: Mapped[Decimal | None] = mapped_column(Numeric(5, 2), nullable=True)
    # When the percent was last given or taken: the last decision about a person counts.
    decided_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)

    member_rows: Mapped[list[DiscountMember]] = relationship(
        back_populates="group", lazy="selectin"
    )

    @property
    def athlete_ids(self) -> list[str]:
        return [r.athlete_id for r in self.member_rows if r.deleted_at is None]

    @property
    def people(self) -> frozenset[str]:
        return frozenset(self.athlete_ids)


class DiscountMember(BusinessModel, Base):
    __tablename__ = "membership_discount_member"

    group_id: Mapped[str] = mapped_column(
        String(26), ForeignKey("membership_discount_group.id", ondelete="CASCADE"), index=True
    )
    athlete_id: Mapped[str] = mapped_column(
        String(26), ForeignKey("athlete.id", ondelete="CASCADE"), index=True
    )

    group: Mapped[DiscountGroup] = relationship(back_populates="member_rows")


_COMMON = "member_club_id IS NULL AND deleted_at IS NULL"
_OWN = "member_club_id IS NOT NULL AND deleted_at IS NULL"


class PaymentDetails(BusinessModel, Base):
    """How to pay the club; with ``member_club_id``, how to pay that member club (it then
    replaces the club's set as a whole). See :mod:`app.modules.membership.payment_details`."""

    __tablename__ = "membership_payment_details"
    __table_args__ = (
        Index(
            "uq_membership_payment_details_common",
            "club_id",
            unique=True,
            sqlite_where=text(_COMMON),
            postgresql_where=text(_COMMON),
        ),
        Index(
            "uq_membership_payment_details_member_club",
            "club_id",
            "member_club_id",
            unique=True,
            sqlite_where=text(_OWN),
            postgresql_where=text(_OWN),
        ),
    )

    member_club_id: Mapped[str | None] = mapped_column(
        String(26), ForeignKey("member_club.id", ondelete="CASCADE"), nullable=True
    )
    recipient: Mapped[str | None] = mapped_column(String(200), nullable=True)
    iban: Mapped[str | None] = mapped_column(String(29), nullable=True)  # without spaces
    tax_code: Mapped[str | None] = mapped_column(String(10), nullable=True)
    bank: Mapped[str | None] = mapped_column(String(120), nullable=True)
    # A template: ``{name}`` the athlete, ``{month}`` the month paid for.
    purpose: Mapped[str | None] = mapped_column(String(160), nullable=True)
    card_number: Mapped[str | None] = mapped_column(String(19), nullable=True)
    pay_url: Mapped[str | None] = mapped_column(String(500), nullable=True)
    note: Mapped[str | None] = mapped_column(String(500), nullable=True)
