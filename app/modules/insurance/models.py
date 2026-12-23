"""Insurance policies of athletes.

A policy is either general (covers a date range) or bought for one competition: then it
links to a :class:`~app.modules.competitions.models.Tournament` and its dates default to
the tournament dates. A scan of the policy (photo or PDF) can be attached; it is served
only through an authorized endpoint.
"""

from __future__ import annotations

from datetime import date

from sqlalchemy import Date, ForeignKey, Index, String, Text, text
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.core.db import Base, BusinessModel
from app.modules.portal.models import PENDING_SQL, DocumentUpload


class InsurancePolicy(BusinessModel, Base):
    __tablename__ = "insurance_policy"
    __audit_private__ = frozenset({"notes"})

    athlete_id: Mapped[str] = mapped_column(
        String(26), ForeignKey("athlete.id", ondelete="CASCADE"), index=True
    )
    provider: Mapped[str] = mapped_column(String(200))
    policy_number: Mapped[str | None] = mapped_column(String(80))
    valid_from: Mapped[date | None] = mapped_column(Date)
    valid_until: Mapped[date] = mapped_column(Date, index=True)
    tournament_id: Mapped[str | None] = mapped_column(
        String(26), ForeignKey("tournament.id", ondelete="SET NULL"), index=True
    )
    scan_key: Mapped[str | None] = mapped_column(String(255))
    notes: Mapped[str | None] = mapped_column(Text)

    tournament = relationship("Tournament", lazy="joined")
    athlete = relationship("Athlete", lazy="select")

    def covers(self, start: date, end: date | None = None) -> bool:
        """True when the policy is valid for every day from ``start`` to ``end``."""
        end = end or start
        return (self.valid_from is None or self.valid_from <= start) and self.valid_until >= end


class PolicyUpload(DocumentUpload, Base):
    """A photo or a PDF of a new policy sent from the personal cabinet. It is no policy
    until somebody of the staff has looked at it and entered what it says: then the file
    becomes the scan of the policy."""

    __tablename__ = "insurance_policy_upload"
    __table_args__ = (
        # One waiting photo per athlete: a new one takes the place of the old one.
        Index(
            "ux_insurance_policy_upload_pending",
            "athlete_id",
            unique=True,
            sqlite_where=text(PENDING_SQL),
            postgresql_where=text(PENDING_SQL),
        ),
    )

    # What the family says the policy ends on; the staff confirms or corrects it.
    valid_until: Mapped[date | None] = mapped_column(Date, nullable=True)
    policy_id: Mapped[str | None] = mapped_column(
        String(26), ForeignKey("insurance_policy.id", ondelete="SET NULL"), nullable=True
    )
