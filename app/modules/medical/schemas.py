"""Pydantic schemas of the medical JSON API.

Creates and updates are ``multipart/form-data`` (they may carry a scan), so their
inputs are FastAPI ``Form``/``File`` parameters; responses use the models below.
"""

from __future__ import annotations

from datetime import date, datetime

from pydantic import BaseModel, Field

from app.modules.medical.domain import Status


class CertificateOut(BaseModel):
    id: str
    athlete_id: str
    athlete_name: str
    issued_on: date
    valid_until: date
    issuer: str | None
    note: str | None
    status: Status
    has_file: bool
    file_url: str | None
    deleted: bool = False


class AthleteMedicalOut(BaseModel):
    athlete_id: str
    athlete_name: str
    status: Status
    current: CertificateOut | None


class ProposalOut(BaseModel):
    change_id: str
    status: str = "pending"


class MyUploadOut(BaseModel):
    """A photo of a new certificate, as the family sees it."""

    id: str
    status: str  # pending | declined
    created_at: datetime
    decision_note: str | None


class MyMedicalOut(BaseModel):
    status: Status
    valid_until: date | None
    upload: MyUploadOut | None


class UploadOut(BaseModel):
    """A photo that waits for the staff."""

    id: str
    athlete_id: str
    athlete_name: str
    author_name: str
    created_at: datetime
    file_url: str


class UploadAcceptIn(BaseModel):
    issued_on: date
    valid_until: date
    issuer: str | None = Field(default=None, max_length=200)
    note: str | None = Field(default=None, max_length=500)


class UploadDeclineIn(BaseModel):
    note: str = Field(max_length=1000)
