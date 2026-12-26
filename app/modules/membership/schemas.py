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
from app.modules.membership.models import DiscountBasis, DiscountKind, PaymentMethod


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
    # ``price`` is the price of a membership without a discount. With a discount
    # (``discount_rule_id`` on creation, or a membership that has one) send
    # ``base_price``, the price before it; the total is computed.
    price: Decimal | None = None
    base_price: Decimal | None = None
    # Creation: the ``rule_id`` of ``GET /membership/discounts/offer`` to accept the
    # offer; left out or null: no discount. ``discount_amount`` (optional) is the sum
    # that was shown: 422 when the offer is another one by now. Update: null takes the
    # stored discount away, any other value is refused.
    discount_rule_id: str | None = Field(default=None, max_length=26)
    discount_amount: Decimal | None = None
    # The number of trainings (null: the plan's number) and the trainings used before
    # the count started. Ranges are checked by the service, as for the money fields.
    sessions_total: int | None = None
    sessions_before: int | None = None
    note: str | None = Field(default=None, max_length=500)
    # Update, optional: ``seen`` of the membership as it was read. 422 when somebody has
    # changed it since.
    was: str | None = Field(default=None, max_length=64)
    # The athlete already has a live membership for some of these days: 409 with
    # ``detail: "membership_overlap"`` and ``memberships`` (the other ones). It can be
    # right (two sections): send ``confirm: true`` to save all the same.
    confirm: bool = False


class RenewalChange(BaseModel):
    """One row of a renewal; what is not sent is as the program proposes it."""

    model_config = ConfigDict(extra="forbid")

    membership_id: str = Field(max_length=26)  # the one that is followed
    plan_id: str | None = Field(default=None, max_length=26)
    start_date: date | None = None
    end_date: date | None = None
    base_price: Decimal | None = None  # before the discount


class RenewalChosen(RenewalChange):
    # Of the preview: what the row promised. Another price or date now: 409.
    token: str = Field(max_length=64)


class RenewalsPreviewIn(BaseModel):
    """Whom: the memberships, the current ones of the athletes, or a tab of the list
    (``expiring``, ``expired``, ``used_up``). The first one that is sent counts."""

    model_config = ConfigDict(extra="forbid")

    membership_ids: list[str] | None = Field(default=None, max_length=500)
    athlete_ids: list[str] | None = Field(default=None, max_length=500)
    tab: str = "expiring"
    club: str = ""
    plan: str = ""
    changes: list[RenewalChange] = Field(default_factory=list, max_length=500)


class RenewalsIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    rows: list[RenewalChosen] = Field(default_factory=list, max_length=500)


class RenewalOut(BaseModel):
    membership_id: str
    athlete_id: str
    athlete_name: str
    status: str
    ends: date
    plan_id: str | None
    plan_name: str | None
    start_date: date | None
    end_date: date | None
    base_price: Decimal | None
    price: Decimal | None
    currency: str
    discount_name: str | None
    debt: dict[str, Decimal]  # what is owed already by currency; empty: nothing, or no right
    overlaps: list[str]  # the memberships for the same days
    notes: list[str]  # why it is worth a look before it is renewed
    errors: dict[str, str]
    proposed: bool  # nothing to think about: ticked on the page
    token: str


class RenewalSkipOut(BaseModel):
    athlete_id: str
    athlete_name: str
    membership_id: str | None
    reason: str


class RenewalsPreviewOut(BaseModel):
    rows: list[RenewalOut]
    skipped: list[RenewalSkipOut]
    unavailable: int
    more: int  # of the list, beyond the 500 of one time
    needs_approval: bool


class RenewalsOut(BaseModel):
    status: str  # done | pending
    created: list[str]  # the new memberships
    skipped: int
    change_id: str | None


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
    # A sum above what is owed for the membership, or a payment like one already
    # recorded (the same membership, sum and day), is asked about: 409 with ``detail``
    # ``payment_over_debt`` or ``payment_duplicate`` (``reasons`` has both when both
    # apply; ``debt`` is what is owed, ``ids`` the payments like this one). Send
    # ``confirm: true`` to record it all the same.
    confirm: bool = False


class PaymentOut(BaseModel):
    id: str
    membership_id: str
    athlete_id: str
    paid_on: date
    amount: Decimal
    method: PaymentMethod
    note: str | None
    deleted: bool


class EarlierDebt(BaseModel):
    membership_id: str
    plan_name: str
    debt: Decimal
    currency: str


class MembershipOut(BaseModel):
    id: str
    athlete_id: str
    athlete_name: str
    plan_id: str
    plan_name: str
    start_date: date
    end_date: date
    # The total to pay: ``base_price`` minus ``discount_amount``, as they were when the
    # membership was issued. ``discount_percent`` is null for a fixed sum.
    price: Decimal
    base_price: Decimal
    discount_amount: Decimal
    discount_name: str | None = None
    discount_percent: Decimal | None = None
    discount_people: int | None = None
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
    # A mark of what can be corrected: send it back as ``was`` to change only what you
    # have read.
    seen: str
    # Of one membership: its own state. In the list: the person's, so one that runs out is
    # "active" once the next one is issued. "upcoming": it has not begun.
    status: Status
    # The next membership of the athlete, when it is issued already (in the list only).
    next_membership_id: str | None = None
    next_start_date: date | None = None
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
    # ``debt`` is what is owed for this membership. ``debt_earlier`` (in the list only,
    # null elsewhere) is what the athlete still owes for the other live memberships:
    # a debt stays when a newer membership is issued, and the athlete is among the
    # debtors (``tab=debtors``) while any of them is not paid, also after leaving the
    # club (``athlete_left``).
    paid: Decimal | None
    debt: Decimal | None
    debt_earlier: list[EarlierDebt] | None = None
    athlete_left: bool = False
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


class SummaryDebt(BaseModel):
    membership_id: str
    debt: Decimal
    earlier: bool  # not the athlete's current membership


class SummaryDebtor(BaseModel):
    """What one athlete owes in one currency, over every live membership that is not
    paid (``memberships``; ``membership_id`` is the first of them, the one to open).
    ``left``: the athlete left the club and still owes."""

    athlete_id: str
    athlete_name: str
    membership_id: str
    debt: Decimal
    currency: str
    left: bool = False
    memberships: list[SummaryDebt] = Field(default_factory=list)


class SummaryOut(BaseModel):
    """Payments received in one month and the debt outstanding today.

    Sums are in ``currency``. ``payments`` counts the payments the sums are made of;
    ``foreign`` the month's payments in another currency, which are in none of the
    sums. A payment counts whatever happened to its membership or the athlete's card
    afterwards. ``debt`` is everything owed in ``currency`` for the live memberships,
    the earlier ones included. ``debtors`` is empty when the administrator hid the list
    of debtors from the user.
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


class DiscountRuleIn(BaseModel):
    """``value``: percent (up to 100) or a sum, by ``kind``. ``plan_ids`` empty: every
    plan. ``starts_on`` / ``ends_on``: the days a membership may start on. ``currency``
    of a sum: the club's when left out."""

    model_config = ConfigDict(extra="forbid")

    name: str = Field(max_length=120)
    basis: DiscountBasis = DiscountBasis.FAMILY
    min_people: int = 2
    kind: DiscountKind = DiscountKind.PERCENT
    value: Decimal
    currency: str | None = Field(default=None, max_length=3)
    plan_ids: list[str] = Field(default_factory=list, max_length=200)
    starts_on: date | None = None
    ends_on: date | None = None
    is_active: bool = True


class DiscountRuleOut(BaseModel):
    id: str
    name: str
    basis: DiscountBasis
    min_people: int
    kind: DiscountKind
    value: Decimal
    currency: str
    plan_ids: list[str]
    starts_on: date | None
    ends_on: date | None
    is_active: bool


class DiscountGroupIn(BaseModel):
    """People joined by hand. The list replaces the members the group has."""

    model_config = ConfigDict(extra="forbid")

    name: str = Field(max_length=120)
    basis: DiscountBasis = DiscountBasis.FAMILY
    athlete_ids: list[str] = Field(max_length=200)


class DiscountPerson(BaseModel):
    athlete_id: str
    athlete_name: str


class DiscountGroupOut(BaseModel):
    id: str
    name: str
    basis: DiscountBasis
    members: list[DiscountPerson]


class DiscountOfferOut(BaseModel):
    """The largest discount that applies. ``people`` is how many were counted, the
    athlete included; ``others`` names those of them the caller may see."""

    rule_id: str
    name: str
    basis: DiscountBasis
    percent: Decimal | None
    people: int
    others: list[DiscountPerson]
    base_price: Decimal
    discount_amount: Decimal
    price: Decimal
    currency: str


class PaymentDetailsIn(BaseModel):
    """How to pay the club, or the member club ``member_club_id``. Every field may be left
    out. ``iban`` and ``card_number``: spaces do not matter, the check digits must fit.
    ``purpose``: a template with ``{name}`` (the athlete) and ``{month}``."""

    model_config = ConfigDict(extra="forbid")

    member_club_id: str | None = None
    recipient: str | None = None
    iban: str | None = None
    tax_code: str | None = None
    bank: str | None = None
    purpose: str | None = None
    card_number: str | None = None
    pay_url: str | None = None
    note: str | None = None
    version: str | None = None


class PaymentDetailsOut(PaymentDetailsIn):
    member_club_name: str | None = None
    filled: bool


class FamilyDiscountIn(BaseModel):
    percent: str = Field(description="More than 0 and not more than 100")


class FamilyDiscountOut(BaseModel):
    percent: Decimal | None
    people: int | None = Field(description="How many of the family are in the club")
    others: list[DiscountPerson]
