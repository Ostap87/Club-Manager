"""Medical certificates (sports-medical clearance) of athletes."""

from __future__ import annotations

from datetime import date

from sqlalchemy import Date, ForeignKey, Index, String
from sqlalchemy.orm import Mapped, mapped_column

from app.core.db import Base, BusinessModel


class MedicalCertificate(BusinessModel, Base):
    __tablename__ = "medical_certificate"
    __audit_private__ = frozenset({"issuer", "note", "file_key"})
    __table_args__ = (Index("ix_medical_certificate_athlete_valid", "athlete_id", "valid_until"),)

    athlete_id: Mapped[str] = mapped_column(
        String(26), ForeignKey("athlete.id", ondelete="CASCADE")
    )
    issued_on: Mapped[date] = mapped_column(Date)
    valid_until: Mapped[date] = mapped_column(Date, index=True)
    issuer: Mapped[str | None] = mapped_column(String(200), nullable=True)
    note: Mapped[str | None] = mapped_column(String(500), nullable=True)
    # Storage key of the scan (re-encoded JPEG or the original PDF); never a user file name.
    file_key: Mapped[str | None] = mapped_column(String(200), nullable=True)
