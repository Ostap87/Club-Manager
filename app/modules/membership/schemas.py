"""Pydantic schemas of the membership JSON API.

Decimal fields carry no ``gt``/``ge`` constraints on purpose: the app-level 422 handler
serialises ``exc.errors()`` with Decimal ``ctx`` values it cannot encode (500). Ranges are
validated by the service and reported as ``validation_error`` with i18n keys instead.
"""

from __future__ import annotations

from datetime import date
from decimal import Decimal

from pydantic import BaseModel, ConfigDict, Field

from app.modules.membership.domain import Status
from app.modules.membership.models import PaymentMethod


class PlanIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: str = Field(max_length=120)
    price: Decimal  # range checked by the service (see module docstring)
    currency: str | None = Field(default=None, max_length=3)
    duration_months: int | None = Field(default=None, ge=1, le=36)
    sessions_count: int | None = Field(default=None, ge=1, le=500)
    # Held private trainings are charged to memberships of this plan, also to those
    # already issued. Left out: a new plan does not count them, an existing one keeps
    # what it has.
    counts_private: bool | None = None
    is_active: bool = True
    sort_order: int = 100


class PlanOut(BaseModel):
    id: str
    name: str
    price: Decimal
    currency: str
    duration_months: int | None
    sessions_count: int | None
    counts_private: bool
    is_active: bool


class MembershipIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    athlete_id: str | None = Field(default=None, max_length=26)
    plan_id: str | None = Field(default=None, max_length=26)
    start_date: date | None = None
    end_date: date | None = None
    price: Decimal | None = None
    # The number of trainings (null: the plan's number) and the trainings used before
    # the count started. Ranges are checked by the service, as for the money fields.
    sessions_total: int | None = None
    sessions_before: int | None = None
    note: str | None = Field(default=None, max_length=500)


class FreezeIn(BaseModel):
    """A freeze period. ``end_date`` is the last frozen day; null: frozen until it is
    ended (``POST .../freezes/{id}/end``)."""

    model_config = ConfigDict(extra="forbid")

    start_date: date | None = None
    end_date: date | None = None
    reason: str | None = Field(default=None, max_length=300)


class FreezeOut(BaseModel):
    id: str
    membership_id: str
    start_date: date
    end_date: date | None  # the last frozen day; null: open
    reason: str | None
    days: int  # frozen days so far (an open period: through yesterday)
    state: str  # current (freezes the membership today) | planned | past
    deleted: bool


class PaymentIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    amount: Decimal
    paid_on: date | None = None
    method: PaymentMethod = PaymentMethod.CASH
    note: str | None = Field(default=None, max_length=300)


class PaymentOut(BaseModel):
    id: str
    membership_id: str
    athlete_id: str
    paid_on: date
    amount: Decimal
    method: PaymentMethod
    note: str | None
    deleted: bool


class MembershipOut(BaseModel):
    id: str
    athlete_id: str
    athlete_name: str
    plan_id: str
    plan_name: str
    start_date: date
    end_date: date
    price: Decimal
    currency: str
    # ``end_date`` is the date that was entered. The membership is valid through
    # ``effective_end_date``: ``end_date`` plus ``frozen_days`` (the days of its freeze
    # periods so far; an open period counts through yesterday). ``frozen``: a period
    # covers today; ``frozen_until`` is its last day (null: open, or not frozen).
    effective_end_date: date
    frozen_days: int
    frozen: bool
    frozen_until: date | None = None
    note: str | None
    status: Status
    # Trainings: all null for a membership by time only. ``sessions_used`` (within the
    # number, with ``sessions_before``), ``sessions_left`` and ``sessions_over`` (present
    # marks beyond the number) are counted from the attendance marks on every request
    # and are null when the attendance module is off in the club.
    sessions_total: int | None = None
    sessions_before: int | None = None
    sessions_used: int | None = None
    sessions_left: int | None = None
    sessions_over: int | None = None
    # Money details need the membership.payment read permission (null otherwise).
    paid: Decimal | None
    debt: Decimal | None
    deleted: bool
    payments: list[PaymentOut] | None = None
    # The freeze periods, the earliest first (null in lists: ask for the membership).
    freezes: list[FreezeOut] | None = None


class ProposalOut(BaseModel):
    change_id: str
    status: str = "pending"


class SummaryPart(BaseModel):
    label: str
    amount: Decimal


class SummaryDebtor(BaseModel):
    athlete_id: str
    athlete_name: str
    membership_id: str
    debt: Decimal
    currency: str


class SummaryOut(BaseModel):
    """Payments received in one month and the debt outstanding today.

    Sums are in ``currency``. ``foreign`` counts the month's payments made in another
    currency: they are in ``payments`` but in none of the sums. ``debtors`` is empty
    when the administrator hid the list of debtors from the user.
    """

    month: str
    currency: str
    received: Decimal
    previous: Decimal
    payments: int
    foreign: int = 0
    payers: int
    by_method: dict[str, Decimal]
    by_club: list[SummaryPart]
    by_plan: list[SummaryPart]
    debt: Decimal
    debtors: list[SummaryDebtor]
