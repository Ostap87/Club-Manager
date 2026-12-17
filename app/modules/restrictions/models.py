"""Injuries and other restrictions of an athlete: not a medical record, only a flag with
a date ("no sparring until the 20th") that the coach sees where it matters: on the
attendance sheet and when a team is picked for a tournament."""

from __future__ import annotations

from datetime import date

from sqlalchemy import Date, ForeignKey, String, Text
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.core.db import Base, BusinessModel


class Restriction(BusinessModel, Base):
    __tablename__ = "restriction"
    __audit_private__ = frozenset({"title", "note"})

    athlete_id: Mapped[str] = mapped_column(
        String(26), ForeignKey("athlete.id", ondelete="CASCADE"), index=True
    )
    # What it is, in the coach's words: "knee sprain", "after flu".
    title: Mapped[str] = mapped_column(String(200))
    # limited: trains with limits; no_training: does not train or compete.
    level: Mapped[str] = mapped_column(String(16), default="limited")
    since: Mapped[date] = mapped_column(Date)
    # Expected end (the last day of the restriction); None: not known yet.
    until: Mapped[date | None] = mapped_column(Date, index=True)
    # Set when the athlete is back earlier or the end was not known.
    closed_on: Mapped[date | None] = mapped_column(Date)
    note: Mapped[str | None] = mapped_column(Text)

    athlete = relationship("Athlete", lazy="select")

    def active_on(self, day: date) -> bool:
        if self.since > day or (self.closed_on is not None and self.closed_on <= day):
            return False
        return self.until is None or self.until >= day
