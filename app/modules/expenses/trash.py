"""What the expenses module puts into the administrator's trash (``app/core/trash.py``)."""

from __future__ import annotations

from sqlalchemy.orm import Session

from app.core.money import fmt_money
from app.core.purge import purge_kind
from app.core.trash import TrashKind, day, join
from app.modules.expenses.models import Expense


def _expense(session: Session, e: Expense) -> str:
    return join(e.category.name, fmt_money(e.amount, e.currency), day(e.spent_on))


KINDS = [
    TrashKind(
        "expense",
        Expense,
        "expenses.trash.expense",
        _expense,
        # The scan of the receipt leaves the disk after the commit.
        purge=purge_kind(files=lambda e: [e.receipt_key]),
        order=76,
    ),
]
