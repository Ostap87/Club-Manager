"""Insurance policies of athletes.

A policy is either general (covers a date range) or bought for one competition: then it
links to a :class:`~app.modules.competitions.models.Tournament` and its dates default to
the tournament dates. When that tournament is deleted for good, the policy keeps its name and
dates (``event_name``) and never becomes a general one. A scan of the policy (photo or PDF)
can be attached; it is served only through an authorized endpoint.
"""

from __future__ import annotations

from datetime import date
from typing import Any

from sqlalchemy import (
    ColumnElement,
    Connection,
    Date,
    ForeignKey,
    Index,
    String,
    Text,
    and_,
    event,
    text,
    update,
)
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.core.db import Base, BusinessModel
from app.modules.competitions.models import Tournament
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
    # The tournament it was bought for, in words, once that tournament is gone for good.
    event_name: Mapped[str | None] = mapped_column(String(255))
    scan_key: Mapped[str | None] = mapped_column(String(255))
    notes: Mapped[str | None] = mapped_column(Text)

    tournament = relationship("Tournament", lazy="joined")
    athlete = relationship("Athlete", lazy="select")

    @property
    def general(self) -> bool:
        """Not bought for one tournament: it says that the athlete is insured."""
        return self.tournament_id is None and self.event_name is None

    @classmethod
    def is_general(cls) -> ColumnElement[bool]:
        """The same for a query."""
        return and_(cls.tournament_id.is_(None), cls.event_name.is_(None))

    def covers(self, start: date, end: date | None = None) -> bool:
        """True when the policy is valid for every day from ``start`` to ``end``."""
        end = end or start
        return (self.valid_from is None or self.valid_from <= start) and self.valid_until >= end


def event_label(t: Tournament) -> str:
    """The name of a tournament with its days: "Кубок (05.04.2026)"."""
    days = f"{t.starts_on:%d.%m.%Y}"
    if t.last_day != t.starts_on:
        days += f"\u2013{t.last_day:%d.%m.%Y}"
    return f"{t.name} ({days})"


@event.listens_for(Tournament, "before_delete")
def _keep_event(_mapper: Any, connection: Connection, t: Tournament) -> None:
    """The database empties ``tournament_id`` of its policies: they keep what they were for."""
    connection.execute(
        update(InsurancePolicy)
        .where(InsurancePolicy.tournament_id == t.id)
        .values(event_name=event_label(t), updated_at=InsurancePolicy.updated_at)
    )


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
