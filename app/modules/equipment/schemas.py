"""API schemas of the equipment: the club's things, their issues and returns."""

from __future__ import annotations

from datetime import date
from decimal import Decimal

from pydantic import BaseModel, ConfigDict, Field

KIND = "kimono | gloves | helmet | shin_guards | protection | pads | clothing | other"
CONDITION = "new | good | worn | damaged | lost (lost or written off)"


class ItemIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: str | None = Field(default=None, description="Required when creating")
    kind: str | None = Field(default=None, description=KIND)
    size: str | None = None
    inventory_number: str | None = Field(
        default=None, description='Unique in the club, kept in upper case; "" clears it'
    )
    condition: str | None = Field(default=None, description=CONDITION)


class ItemOut(BaseModel):
    id: str
    name: str
    kind: str
    size: str | None
    inventory_number: str | None
    condition: str
    status: str = Field(description="free | issued | overdue | lost")
    due_on: date | None = Field(default=None, description="When the thing is to be returned")


class IssueIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    item_id: str
    athlete_id: str
    issued_on: str | None = Field(default=None, description="ISO date; today when left out")
    due_on: str = Field(description="ISO date: when the thing is to be returned")
    deposit: Decimal | str | None = Field(default=None, description='500, "500" or "500,50"')
    currency: str | None = Field(default=None, description="UAH | EUR | USD")
    note: str | None = Field(default=None, description="For the staff only")


class IssuePatch(BaseModel):
    model_config = ConfigDict(extra="forbid")

    issued_on: str | None = None
    due_on: str | None = None
    deposit: Decimal | str | None = Field(default=None, description='"" clears it')
    currency: str | None = None
    note: str | None = None


class ReturnIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    returned_on: str | None = Field(default=None, description="ISO date; today when left out")
    condition: str = Field(description=CONDITION)


class IssueOut(BaseModel):
    id: str
    item_id: str
    item_name: str
    inventory_number: str | None
    athlete_id: str
    athlete_name: str
    issued_on: date
    due_on: date
    deposit: Decimal | None
    currency: str
    note: str | None
    returned_on: date | None
    returned_condition: str | None
    status: str = Field(description="open | overdue | returned")
