"""Medical certificates (sports-medical clearance) of athletes."""

from __future__ import annotations

from datetime import date

from sqlalchemy import Date, ForeignKey, Index, String, text
from sqlalchemy.orm import Mapped, mapped_column

from app.core.db import Base, BusinessModel
from app.modules.portal.models import PENDING_SQL, DocumentUpload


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


class CertificateUpload(DocumentUpload, Base):
    """A photo or a PDF of a new certificate sent from the personal cabinet. It is no
    certificate until somebody of the staff has looked at it and entered its dates: then
    the file moves to the certificate."""

    __tablename__ = "medical_certificate_upload"
    __table_args__ = (
        # One waiting photo per athlete: a new one takes the place of the old one.
        Index(
            "ux_medical_certificate_upload_pending",
            "athlete_id",
            unique=True,
            sqlite_where=text(PENDING_SQL),
            postgresql_where=text(PENDING_SQL),
        ),
    )

    certificate_id: Mapped[str | None] = mapped_column(
        String(26),
        # Named by hand: the usual name is longer than PostgreSQL takes.
        ForeignKey(
            "medical_certificate.id",
            ondelete="SET NULL",
            name="fk_medical_certificate_upload_certificate",
        ),
        nullable=True,
    )
