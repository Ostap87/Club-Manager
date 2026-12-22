"""Demo expenses: this month and the one before, in the standard categories."""

from __future__ import annotations

from datetime import timedelta
from decimal import Decimal

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.context import ClubContext
from app.modules.expenses.models import Expense, ExpenseCategory
from app.modules.expenses.service import STANDARD

NAMES = ("Оренда", "Обладнання", "Турніри", "Зарплати", "Інше")
# days ago, category, amount, note
DEMO = (
    (0, "equipment", "1850.50", "Рукавиці та лапи для залу"),
    (2, "rent", "12000", "Оренда залу за місяць"),
    (9, "other", "640", "Аптечка й вода"),
    (31, "rent", "12000", "Оренда залу за місяць"),
    (33, "salaries", "18000", None),
    (36, "tournaments", "4200", "Внески за участь"),
)


def seed(db: Session, ctx: ClubContext, count: int) -> None:
    if db.scalar(select(Expense.id).where(Expense.club_id == ctx.club_id).limit(1)):
        return
    found = {
        c.code: c
        for c in db.scalars(select(ExpenseCategory).where(ExpenseCategory.club_id == ctx.club_id))
    }
    for i, (code, name) in enumerate(zip(STANDARD, NAMES, strict=True)):
        if code not in found:
            found[code] = ExpenseCategory(
                club_id=ctx.club_id, code=code, name=name, sort_order=(i + 1) * 10
            )
            db.add(found[code])
    db.flush()
    today = ctx.today()
    for days, code, amount, note in DEMO:
        db.add(
            Expense(
                club_id=ctx.club_id,
                spent_on=today - timedelta(days=days),
                category_id=found[code].id,
                amount=Decimal(amount),
                note=note,
            )
        )
