"""The club's expenses and their categories."""

from __future__ import annotations

from datetime import date
from decimal import Decimal

from sqlalchemy import Boolean, Date, ForeignKey, Index, Integer, Numeric, String, Text, text
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.core.db import Base, BusinessModel


class ExpenseCategory(BusinessModel, Base):
    """What the club spends money on. The standard ones (``code``) are created the first
    time somebody who may record expenses opens the section; the club renames them,
    switches them off and adds its own. Nothing is deleted: expenses name them."""

    __tablename__ = "expense_category"
    __table_args__ = (
        Index(
            "uq_expense_category_club_code",
            "club_id",
            "code",
            unique=True,
            sqlite_where=text("code IS NOT NULL"),
            postgresql_where=text("code IS NOT NULL"),
        ),
    )

    # rent | equipment | tournaments | salaries | other; None: the club's own.
    code: Mapped[str | None] = mapped_column(String(24), nullable=True)
    name: Mapped[str] = mapped_column(String(80))
    sort_order: Mapped[int] = mapped_column(Integer, default=0)
    # False: not offered for a new expense; the recorded ones keep it.
    is_active: Mapped[bool] = mapped_column(Boolean, default=True)


class Expense(BusinessModel, Base):
    __tablename__ = "expense"
    __table_args__ = (Index("ix_expense_club_spent_on", "club_id", "spent_on"),)
    # A note may name a person (whose salary, who was paid back).
    __audit_private__ = frozenset({"note", "receipt_key"})

    spent_on: Mapped[date] = mapped_column(Date)
    category_id: Mapped[str] = mapped_column(
        String(26), ForeignKey("expense_category.id", ondelete="RESTRICT"), index=True
    )
    amount: Mapped[Decimal] = mapped_column(Numeric(12, 2))
    # The installation's currency on the day the expense was recorded.
    currency: Mapped[str] = mapped_column(String(3), default="UAH")
    note: Mapped[str | None] = mapped_column(Text, nullable=True)
    receipt_key: Mapped[str | None] = mapped_column(String(255), nullable=True)

    category = relationship("ExpenseCategory", lazy="joined")
