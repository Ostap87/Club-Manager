"""Pydantic schemas of the medical JSON API.

Creates and updates are ``multipart/form-data`` (they may carry a scan), so their
inputs are FastAPI ``Form``/``File`` parameters; responses use the models below.
"""

from __future__ import annotations

from datetime import date

from pydantic import BaseModel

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
