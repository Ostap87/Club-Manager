"""When and how an order was paid, and what the shop took in during a month.

An order paid before 1.5.0 is only marked as paid: it has no day. Nobody guesses one; the
page of the orders and the card «Доходи й витрати» say how many there are.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from datetime import date
from decimal import Decimal
from typing import Any

from sqlalchemy import and_, func, select
from sqlalchemy.orm import Session

from app.core.errors import ValidationFailed
from app.modules.shop.models import ShopOrder

METHODS = ("cash", "card", "transfer", "other")
FIRST_DAY = date(2000, 1, 1)
CANCELLED = "cancelled"


def flag(value: Any) -> bool:
    if isinstance(value, str):
        return value.lower() in ("1", "true", "on", "yes")
    return bool(value)


def clean_payment(raw: Mapping[str, Any], order: ShopOrder, today: date) -> dict[str, Any]:
    """The payment as it is sent: ``paid``, ``paid_on``, ``paid_method``. An order that
    becomes paid gets today unless a day is named; one that was paid already keeps its
    day, also when it has none."""
    said = raw.get("paid")
    paid = order.paid if said is None else flag(said)
    day, method = raw.get("paid_on"), raw.get("paid_method")
    if not paid:
        if said is None and (day or method):
            raise ValidationFailed({"paid_on": "shop.error.not_paid"})
        return {} if said is None else {"paid": False, "paid_on": None, "paid_method": None}
    values: dict[str, Any] = {"paid": True}
    if day not in (None, ""):
        try:
            on = day if isinstance(day, date) else date.fromisoformat(str(day).strip())
        except ValueError:
            raise ValidationFailed({"paid_on": "shop.error.paid_on"}) from None
        if not FIRST_DAY <= on <= today:
            raise ValidationFailed({"paid_on": "shop.error.paid_on"})
        values["paid_on"] = on
    elif not order.paid:
        values["paid_on"] = today
    if method not in (None, ""):
        if method not in METHODS:
            raise ValidationFailed({"paid_method": "shop.error.paid_method"})
        values["paid_method"] = method
    return values


@dataclass(frozen=True)
class Income:
    """Paid orders of a month in one currency."""

    value: Decimal
    foreign: int  # paid in the month in another currency: not in the sum
    unpriced: int  # paid in the month, with no price on the order


def income(session: Session, club_id: str, first: date, until: date, currency: str) -> Income:
    """What the orders paid from ``first`` up to ``until`` (not included) brought. An
    order cancelled later is not in it: the money went back."""
    rows = session.execute(
        select(ShopOrder.price, ShopOrder.quantity, ShopOrder.currency).where(
            ShopOrder.club_id == club_id,
            ShopOrder.deleted_at.is_(None),
            ShopOrder.paid.is_(True),
            ShopOrder.status != CANCELLED,
            ShopOrder.paid_on >= first,
            ShopOrder.paid_on < until,
        )
    ).all()
    value = sum(
        (Decimal(price) * n for price, n, cur in rows if price is not None and cur == currency),
        Decimal("0.00"),
    )
    return Income(
        value,
        sum(1 for price, _, cur in rows if price is not None and cur != currency),
        sum(1 for price, _, _ in rows if price is None),
    )


def undated() -> Any:
    """Paid, and nobody knows when: orders of before 1.5.0."""
    return and_(
        ShopOrder.paid.is_(True), ShopOrder.paid_on.is_(None), ShopOrder.status != CANCELLED
    )


def undated_count(session: Session, club_id: str) -> int:
    stmt = select(func.count(ShopOrder.id)).where(
        ShopOrder.club_id == club_id, ShopOrder.deleted_at.is_(None), undated()
    )
    return int(session.scalar(stmt) or 0)
