"""Equipment the club lends: the things it owns and who has them.

A thing (a kimono, a pair of gloves) is one physical object. An issue is one loan of it to
an athlete; it is open until the thing is returned. The database itself refuses a second
open issue of the same thing (``uq_equipment_issue_open``), whatever the service checks.
"""

from __future__ import annotations

from datetime import date
from decimal import Decimal

from sqlalchemy import Date, ForeignKey, Index, Numeric, String, Text, text
from sqlalchemy.orm import Mapped, mapped_column

from app.core.db import Base, BusinessModel

OPEN = "deleted_at IS NULL AND returned_on IS NULL"
NUMBERED = "deleted_at IS NULL AND inventory_number IS NOT NULL"


class EquipmentItem(BusinessModel, Base):
    __tablename__ = "equipment_item"
    __table_args__ = (
        Index(
            "uq_equipment_item_club_number",
            "club_id",
            "inventory_number",
            unique=True,
            sqlite_where=text(NUMBERED),
            postgresql_where=text(NUMBERED),
        ),
    )

    name: Mapped[str] = mapped_column(String(160))
    kind: Mapped[str] = mapped_column(String(24), default="other")  # service.KINDS
    size: Mapped[str | None] = mapped_column(String(40), nullable=True)
    # Kept in upper case; None: the thing has no number.
    inventory_number: Mapped[str | None] = mapped_column(String(40), nullable=True)
    condition: Mapped[str] = mapped_column(String(16), default="good")  # service.CONDITIONS


class EquipmentIssue(BusinessModel, Base):
    """One loan of a thing to an athlete; ``created_by`` is who gave it out."""

    __tablename__ = "equipment_issue"
    __table_args__ = (
        Index(
            "uq_equipment_issue_open",
            "item_id",
            unique=True,
            sqlite_where=text(OPEN),
            postgresql_where=text(OPEN),
        ),
        Index("ix_equipment_issue_club_due", "club_id", "due_on"),
    )
    __audit_private__ = frozenset({"note"})

    item_id: Mapped[str] = mapped_column(
        String(26), ForeignKey("equipment_item.id", ondelete="CASCADE"), index=True
    )
    athlete_id: Mapped[str] = mapped_column(
        String(26), ForeignKey("athlete.id", ondelete="CASCADE"), index=True
    )
    issued_on: Mapped[date] = mapped_column(Date)
    due_on: Mapped[date] = mapped_column(Date)
    # None: no deposit was taken.
    deposit: Mapped[Decimal | None] = mapped_column(Numeric(10, 2), nullable=True)
    currency: Mapped[str] = mapped_column(String(3), default="UAH")
    note: Mapped[str | None] = mapped_column(Text, nullable=True)
    # None: the thing is still with the athlete.
    returned_on: Mapped[date | None] = mapped_column(Date, nullable=True)
    returned_condition: Mapped[str | None] = mapped_column(String(16), nullable=True)

    @property
    def is_open(self) -> bool:
        return self.returned_on is None

    def overdue_on(self, today: date) -> bool:
        return self.returned_on is None and self.due_on < today
