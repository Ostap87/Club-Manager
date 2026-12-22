"""JSON shapes of ``/api/v1/private-trainings``. The ranges are checked by the service,
which answers 422 with a message key per field."""

from __future__ import annotations

from datetime import date, datetime
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

from app.modules.private_training.models import TrainingStatus
from app.modules.private_training.service import ATHLETES_MAX, NOTE_MAX, PLACE_MAX

ChargeState = Literal[
    "charged", "over", "by_time", "not_counted", "frozen", "none", "not_charged", "cancelled"
]


class PrivateTrainingIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    # Left out: the signed-in person. Only an administrator may name somebody else.
    coach_user_id: str | None = Field(default=None, max_length=26)
    athlete_ids: list[str] = Field(max_length=ATHLETES_MAX)
    discipline_id: str | None = Field(default=None, max_length=26)
    held_on: date
    starts_at: str = Field(max_length=8, examples=["18:30"])
    duration_min: int | None = Field(default=None, description="Minutes; 60 when left out")
    place: str | None = Field(default=None, max_length=PLACE_MAX)
    note: str | None = Field(default=None, max_length=NOTE_MAX)
    status: TrainingStatus = TrainingStatus.PLANNED


class PrivateTrainingPatch(BaseModel):
    """Only the fields sent are changed. ``status`` "held" writes one training off every
    athlete's membership whose plan counts private trainings, however often it is sent;
    another status gives it back."""

    model_config = ConfigDict(extra="forbid")

    coach_user_id: str | None = Field(default=None, max_length=26)
    athlete_ids: list[str] | None = Field(default=None, max_length=ATHLETES_MAX)
    discipline_id: str | None = Field(default=None, max_length=26)
    held_on: date | None = None
    starts_at: str | None = Field(default=None, max_length=8)
    duration_min: int | None = None
    place: str | None = Field(default=None, max_length=PLACE_MAX)
    note: str | None = Field(default=None, max_length=NOTE_MAX)
    status: TrainingStatus | None = None


class ParticipantOut(BaseModel):
    athlete_id: str
    athlete_name: str
    # What the training does to the athlete's membership, or would do once it is held
    # (``planned``). "not_charged" stands for every reason when the viewer may not read
    # memberships; null: memberships are off for the club.
    charge: ChargeState | None
    # For those who may read memberships.
    membership_id: str | None = None
    plan_name: str | None = None
    sessions_left: int | None = None
    sessions_total: int | None = None


class PrivateTrainingOut(BaseModel):
    id: str
    coach_user_id: str | None
    coach_name: str | None
    discipline_id: str | None
    discipline_name: str | None
    held_on: date
    starts_at: str
    ends_at: str
    duration_min: int
    place: str | None
    note: str | None
    status: TrainingStatus
    participants: list[ParticipantOut]
    hidden_participants: int = Field(description="Athletes of the training you may not see")
    deleted_participants: int = Field(description="Athletes whose record is deleted")
    created_at: datetime
