"""Domain events published by the medical module."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date

from app.core.events.bus import DomainEvent


@dataclass(frozen=True, kw_only=True)
class MedicalCertExpiring(DomainEvent):
    """An athlete's current certificate ends in exactly ``EXPIRING_DAYS`` days."""

    athlete_id: str
    valid_until: date


@dataclass(frozen=True, kw_only=True)
class CertificateUploadDecided(DomainEvent):
    """The staff confirmed or declined a photo sent from the personal cabinet."""

    upload_id: str
