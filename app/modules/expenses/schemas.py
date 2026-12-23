"""API schemas of the club's expenses."""

from __future__ import annotations

from datetime import date
from decimal import Decimal

from pydantic import BaseModel, ConfigDict, Field


class ExpenseIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    spent_on: date | str | None = Field(
        default=None, description="YYYY-MM-DD, not in the future. Required when creating"
    )
    category_id: str | None = Field(default=None, description="Required when creating")
    amount: Decimal | str | None = Field(
        default=None, description='1200, "1200.50" or "1200,50". Required when creating'
    )
    note: str | None = Field(default=None, description='Up to 1000 characters; "" clears it')


class ExpenseOut(BaseModel):
    id: str
    spent_on: date
    category_id: str
    category: str
    amount: Decimal
    currency: str
    note: str | None
    receipt_url: str | None = Field(description="Where the scan is served, with the same right")


class CategoryTotalOut(BaseModel):
    category_id: str
    category: str
    amount: Decimal


class MonthOut(BaseModel):
    month: str = Field(description="YYYY-MM")
    currency: str
    total: Decimal = Field(description="The sum of the month's expenses in ``currency``")
    previous: Decimal = Field(description="The same for the month before")
    change: Decimal
    foreign: int = Field(description="Expenses in another currency: listed, not added up")
    by_category: list[CategoryTotalOut]
    expenses: list[ExpenseOut] = Field(description="The newest first")


class CategoryIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: str | None = Field(default=None, description="Required when creating")
    sort_order: int | None = None
    is_active: bool | None = Field(
        default=None, description="false: not offered for new expenses; recorded ones keep it"
    )


class CategoryOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: str
    code: str | None = Field(
        description="rent | equipment | tournaments | salaries | other; null: the club's own"
    )
    name: str
    sort_order: int
    is_active: bool
