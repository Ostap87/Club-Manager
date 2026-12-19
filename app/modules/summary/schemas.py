"""API schemas of the monthly summary."""

from __future__ import annotations

from typing import Any

from pydantic import BaseModel, Field


class SectionOut(BaseModel):
    key: str = Field(description="athletes | attendance | money, or a section of another module")
    title: str = Field(description="The card's title, translated")
    data: dict[str, Any] = Field(
        description=(
            "The figures of the card. A figure compared with the month before is "
            '{"value", "previous", "change"}. athletes: active, new (every athlete '
            "added in the month), trial_new (of them, the newcomers the trials list "
            "shows with newcomers=1; null without the right to read trials or with that "
            "module off), left, links; "
            "attendance: trainings, present, average, average_previous, top (the five "
            "athletes who came most: athlete_id, name, count); money: received, previous, "
            "change, debt (decimal strings in the club's currency), currency, payments, "
            "payers, display (formatted texts), link"
        )
    )


class SummaryOut(BaseModel):
    month: str = Field(description="YYYY-MM")
    previous: str = Field(description="The month the figures are compared with, YYYY-MM")
    empty: bool = Field(description="Nothing to show: no section has figures")
    sections: list[SectionOut]


class SendOut(BaseModel):
    month: str
    letters: int = Field(description="Recipients with something to read")
    emails: int = Field(description="Letters sent by e-mail")
    telegram: int = Field(description="Messages queued for Telegram")
