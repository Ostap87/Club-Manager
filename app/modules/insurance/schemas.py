"""API schemas for insurance policies."""

from __future__ import annotations

from datetime import date, datetime

from pydantic import BaseModel, ConfigDict, Field


class InsuranceIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    provider: str | None = None
    policy_number: str | None = None
    valid_from: str | None = Field(default=None, description="ISO date")
    valid_until: str | None = Field(
        default=None, description="ISO date; defaults to the tournament's last day"
    )
    tournament_id: str | None = Field(
        default=None, description="Set when the policy was bought for one competition"
    )
    notes: str | None = None


class InsuranceOut(BaseModel):
    id: str
    athlete_id: str
    provider: str
    policy_number: str | None
    valid_from: date | None
    valid_until: date
    tournament_id: str | None
    event_name: str | None = Field(
        description="The tournament it was bought for, when that one was deleted for good"
    )
    notes: str | None
    status: str = Field(
        description="valid | expiring | expired | upcoming | dates (bought for a tournament "
        "ahead whose days it does not cover: the dates need checking)"
    )
    has_scan: bool


class MyPolicyUploadOut(BaseModel):
    """A photo of a new policy, as the family sees it."""

    id: str
    status: str  # pending | declined
    created_at: datetime
    valid_until: date | None
    decision_note: str | None


class MyInsuranceOut(BaseModel):
    status: str = Field(description="valid | expiring | expired | upcoming | none")
    valid_until: date | None
    upload: MyPolicyUploadOut | None


class PolicyUploadOut(BaseModel):
    """A photo that waits for the staff."""

    id: str
    athlete_id: str
    athlete_name: str
    author_name: str
    created_at: datetime
    valid_until: date | None = Field(description="What the family wrote; not checked")
    file_url: str


class PolicyUploadDeclineIn(BaseModel):
    note: str = Field(max_length=1000)
