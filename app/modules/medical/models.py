"""Medical certificates (sports-medical clearance) of athletes."""

from __future__ import annotations

from datetime import date, datetime

from sqlalchemy import Date, DateTime, ForeignKey, Index, String, text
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


PENDING, ACCEPTED, DECLINED, WITHDRAWN = "pending", "accepted", "declined", "withdrawn"
_PENDING = "status = 'pending' AND deleted_at IS NULL"


class CertificateUpload(BusinessModel, Base):
    """A photo or a PDF of a new certificate sent from the personal cabinet. It is no
    certificate until somebody of the staff has looked at it and entered its dates: then
    the file moves to the certificate. A declined or withdrawn one loses its file."""

    __tablename__ = "medical_certificate_upload"
    __audit_private__ = frozenset({"file_key", "decision_note"})
    __table_args__ = (
        # One waiting photo per athlete: a new one takes the place of the old one.
        Index(
            "ux_medical_certificate_upload_pending",
            "athlete_id",
            unique=True,
            sqlite_where=text(_PENDING),
            postgresql_where=text(_PENDING),
        ),
    )

    athlete_id: Mapped[str] = mapped_column(
        String(26), ForeignKey("athlete.id", ondelete="CASCADE"), index=True
    )
    file_key: Mapped[str | None] = mapped_column(String(200), nullable=True)
    status: Mapped[str] = mapped_column(String(12), default=PENDING)
    # Kept as written: the account may be renamed or removed later.
    author_name: Mapped[str] = mapped_column(String(200), default="")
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
    decided_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    decision_note: Mapped[str | None] = mapped_column(String(300), nullable=True)
