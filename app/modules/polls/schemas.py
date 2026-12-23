"""API schemas of the polls."""

from __future__ import annotations

from datetime import date, datetime

from pydantic import BaseModel, Field


class PollOut(BaseModel):
    id: str
    broadcast_id: str | None
    kind: str
    subject: str | None
    subject_on: date | None
    question: str
    options: list[str]
    multiple: bool
    anonymous: bool
    is_open: bool
    closes_at: datetime


class OptionOut(BaseModel):
    text: str
    total: int
    percent: int
    cabinet: int | None = Field(description="None: too few votes of an anonymous poll to show")
    telegram: int | None


class AnswerOut(BaseModel):
    athlete_id: str
    athlete: str
    choices: list[str]
    channel: str
    at: datetime


class WaitingOut(BaseModel):
    athlete_id: str
    athlete: str


class ResultsOut(BaseModel):
    poll: PollOut
    invited: int
    voted: int
    hidden: str = Field(
        description=(
            'Why there are no totals. An anonymous poll: "open" (they appear when it closes) '
            'or "few" (fewer than three votes). Any poll: "people" (its recipients are not '
            "yours to know; the numbers are 0). Empty when the totals are here."
        )
    )
    voted_cabinet: int | None
    voted_telegram: int | None
    options: list[OptionOut]
    answers: list[AnswerOut] = Field(description="Always empty for an anonymous poll")
    waiting: list[WaitingOut] = Field(description="Not answered yet; empty for an anonymous poll")
    unseen: int = Field(description="Athletes counted in the totals whom the caller may not see")
    not_in_telegram: int = Field(
        description="Chats that have got the text of the broadcast but not the poll itself"
    )


class MyPollOut(BaseModel):
    id: str
    question: str
    options: list[str]
    multiple: bool
    anonymous: bool
    is_open: bool
    closes_at: datetime
    answered: bool
    can_answer: bool
    choices: list[int] = Field(description="Positions of the chosen options; not of an anonymous")


class VoteIn(BaseModel):
    choices: list[int] = Field(description="Positions of the chosen options, from 0", max_length=10)
