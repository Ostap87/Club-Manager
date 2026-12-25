"""API schemas of the shop: catalogue items and order requests."""

from __future__ import annotations

from datetime import date, datetime
from decimal import Decimal

from pydantic import BaseModel, ConfigDict, Field

from app.modules.shop.basket import LINES_MAX


class ItemIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    code: str | None = Field(
        default=None, description='The club\'s own code ("KIM-A-WHITE"); "" clears it'
    )
    name: str | None = Field(default=None, description="Required when creating")
    category: str | None = Field(
        default=None,
        description="kimono | belt | rashguard | shorts | gloves | protection | merch | other",
    )
    description: str | None = None
    price: Decimal | str | None = Field(
        default=None, description='1200, "1200" or "1200,50"; "" means "ask for the price"'
    )
    currency: str | None = Field(default=None, description="UAH | EUR | USD")
    sizes: list[str] | None = Field(default=None, description="What can be chosen: S, M, L")
    count_stock: bool | None = Field(
        default=None, description="true: the number left of each size decides what can be had"
    )
    availability: str | None = Field(
        default=None,
        description="in_stock | to_order | out. Of an item that counts: to_order goes on "
        "taking requests after the last one, anything else does not",
    )
    expected_on: date | str | None = Field(
        default=None, description='About when it should arrive (to_order); "" clears it'
    )
    is_active: bool | None = Field(default=None, description="false: off the catalogue")
    sort_order: int | None = None


class SizeOut(BaseModel):
    id: str
    name: str = Field(description='"": the item has no sizes')
    availability: str = Field(description="What can be had now: in_stock | to_order | out")
    availability_set: str | None = Field(description="Apart from the item; null: as the item says")
    stock: int | None = Field(description="How many are left; null: nobody counts")
    expected_on: date | None
    height: str | None
    weight: str | None
    ounces: str | None


class PhotoOut(BaseModel):
    id: str
    url: str


class ItemOut(BaseModel):
    id: str
    code: str | None
    name: str
    category: str
    description: str | None
    price: Decimal | None
    currency: str
    sizes: list[str]
    size_rows: list[SizeOut]
    count_stock: bool
    stock: int | None = Field(description="How many are left in all sizes; null: nobody counts")
    availability: str = Field(description="What can be had now: in_stock | to_order | out")
    availability_set: str = Field(description="As it was set on the item")
    expected_on: date | None
    is_active: bool
    sort_order: int
    photo_url: str | None
    thumb_url: str | None
    photos: list[PhotoOut] = Field(description="The photos besides the main one")


class OrderIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    item_id: str
    athlete_id: str | None = Field(default=None, description="The athlete it is for")
    customer: str | None = Field(default=None, description="Who it is for, if not an athlete")
    size: str | None = Field(default=None, description="One of the item's sizes, if it has any")
    quantity: int = 1
    note: str | None = None


class LineIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    item_id: str
    size: str | None = None
    quantity: int = 1


class TogetherIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    lines: list[LineIn] = Field(min_length=1, max_length=LINES_MAX)
    athlete_id: str | None = Field(default=None, description="The athlete it is for")
    customer: str | None = Field(default=None, description="Who it is for, if not an athlete")
    note: str | None = None
    issued: bool = Field(default=False, description="Handed over at once")
    paid: bool | None = None
    paid_on: date | None = None
    paid_method: str | None = Field(default=None, description="cash | card | transfer | other")


class StepIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    status: str | None = Field(default=None, description="ordered | ready | issued | cancelled")
    paid: bool | None = None
    paid_on: date | None = None
    paid_method: str | None = None
    was: str | None = Field(
        default=None,
        description="`seen` of all the things ordered together, in the order of their ids, "
        "joined by commas: refused (422) when somebody changed any of them since",
    )


class OrderPatch(BaseModel):
    model_config = ConfigDict(extra="forbid")

    status: str | None = Field(
        default=None, description="new | ordered | ready | issued | cancelled"
    )
    paid: bool | None = Field(
        default=None, description="true: paid today, unless paid_on names the day"
    )
    paid_on: date | None = None
    paid_method: str | None = Field(default=None, description="cash | card | transfer | other")
    price: str | float | None = Field(
        default=None, description='Of one piece, as agreed; "" clears it'
    )
    note: str | None = Field(
        default=None,
        description="Not for a request made from a cabinet: its note is the account's own",
    )
    was: str | None = Field(
        default=None,
        description="`seen` of the order as it was read: refused (422) when somebody changed "
        "since the status, or the payment or the price that this writes",
    )


class OrderOut(BaseModel):
    id: str
    item_id: str | None
    item_name: str
    athlete_id: str | None
    athlete_name: str | None
    customer: str | None
    size: str | None
    quantity: int
    price: Decimal | None
    total: Decimal | None
    currency: str
    status: str
    paid: bool
    paid_on: date | None = Field(
        description="null on a paid order: marked before 1.5.0, the day is not known"
    )
    paid_method: str | None
    basket_id: str | None = Field(description="The same for the things ordered together")
    note: str | None
    from_cabinet: str | None = Field(
        default=None,
        description="The account that asked from a personal cabinet; null: recorded by the staff",
    )
    created_at: datetime
    seen: str = Field(description="Send it back as `was` to change only what you have read")
