"""Expenses: access, validation, the receipt, the month's figures and the CSV.

One resource, ``expense``: "read" shows the expenses, "write" records and changes them
and the categories; deleting is an administrator's. Expenses belong to the whole club,
not to one of its member clubs, so whoever may read them sees all of them.

Every total is the sum of the recorded amounts as ``Decimal``. An expense in another
currency than the installation's (the setting was changed later) is listed and never
added up.
"""

from __future__ import annotations

import csv
import io
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from datetime import date
from decimal import Decimal
from typing import Any

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.core.audit.service import record
from app.core.context import ClubContext
from app.core.db import savepoint
from app.core.errors import ValidationFailed
from app.core.i18n import get_translator
from app.core.money import parse_money
from app.core.rbac.service import PermissionService
from app.core.reports import csv_safe
from app.core.search import matches, words
from app.core.storage import (
    current_storage,
    delete_after_commit,
    new_key,
    put_for_row,
    storage_settings,
)
from app.core.storage.images import document
from app.core.tenancy import NotFound, TenantRepository
from app.modules.expenses.models import Expense, ExpenseCategory

MODULE = "expenses"
EXPENSE = "expense"  # permission resource: expense.read / .create / .update
AREA = "expenses"  # the storage area of the receipts
STANDARD = ("rent", "equipment", "tournaments", "salaries", "other")
ZERO = Decimal("0.00")
AMOUNT_MAX = Decimal("999999999.99")
NOTE_MAX, NAME_MAX, ORDER_MAX = 1000, 80, 9999
FIRST_DAY = date(2000, 1, 1)
FIELDS = ("spent_on", "category_id", "amount", "note")
RECEIPT = "receipt"  # the form field of the scan


@dataclass(frozen=True)
class ExpenseFilter:
    """Which expenses of a month: of these categories, with every word of ``q`` in the
    category or the note, with a receipt ("yes") or without one ("no"), of an amount."""

    categories: tuple[str, ...] = ()
    q: str = ""
    receipt: str = ""
    amount: tuple[Decimal | None, Decimal | None] = (None, None)


EVERYTHING = ExpenseFilter()


class BadMonth(ValueError):
    """Not ``YYYY-MM``, or a month no expense can be in."""


def add_months(first: date, months: int) -> date:
    y, m = divmod(first.year * 12 + first.month - 1 + months, 12)
    return date(y, m + 1, 1)


def month_key(first: date) -> str:
    return f"{first.year:04d}-{first.month:02d}"


def parse_month(raw: str | None, today: date) -> date:
    """The first day of ``YYYY-MM``; empty: the current month. :class:`BadMonth` for
    anything else, for a month to come and for one before 2000."""
    value = (raw or "").strip()
    if not value:
        return today.replace(day=1)
    year, _, month = value.partition("-")
    if not (len(value) == 7 and value.isascii() and year.isdigit() and month.isdigit()):
        raise BadMonth(value)
    try:
        first = date(int(year), int(month), 1)
    except ValueError:
        raise BadMonth(value) from None
    if not FIRST_DAY <= first <= today:
        raise BadMonth(value)
    return first


@dataclass
class CategoryTotal:
    category: ExpenseCategory
    amount: Decimal


@dataclass
class Month:
    """The expenses of a month (of one category, when it is chosen)."""

    first: date
    currency: str
    rows: list[Expense] = field(default_factory=list)
    total: Decimal = ZERO
    previous: Decimal = ZERO  # the month before
    by_category: list[CategoryTotal] = field(default_factory=list)
    foreign: int = 0  # rows in another currency: listed, not added up

    @property
    def change(self) -> Decimal:
        return self.total - self.previous


class _Expenses(TenantRepository[Expense]):
    model = Expense


class _Categories(TenantRepository[ExpenseCategory]):
    model = ExpenseCategory


class ExpenseService:
    def __init__(
        self, session: Session, ctx: ClubContext, perms: PermissionService | None = None
    ) -> None:
        self.session = session
        self.ctx = ctx
        self.perms = perms or PermissionService(session, ctx.actor)
        self.repo = _Expenses(session, ctx)
        self.categories_repo = _Categories(session, ctx)
        self.currency = storage_settings().currency

    def can(self, action: str) -> bool:
        return self.perms.can(f"{EXPENSE}.{action}")

    def require(self, action: str) -> None:
        self.perms.require(f"{EXPENSE}.{action}")

    # ---- categories -------------------------------------------------------------------

    def ensure_categories(self) -> None:
        """The standard categories, once per club, for somebody who may record expenses.
        Two first visits at once: the unique index refuses the second set."""
        if not self.can("create"):
            return
        found = self.session.scalar(
            select(ExpenseCategory.id).where(ExpenseCategory.club_id == self.ctx.club_id).limit(1)
        )
        if found is not None:
            return
        t = get_translator(storage_settings().default_locale)
        try:
            with savepoint(self.session):
                for i, code in enumerate(STANDARD):
                    self.categories_repo.add(
                        ExpenseCategory(
                            code=code,
                            name=t.gettext(f"expenses.standard.{code}"),
                            sort_order=(i + 1) * 10,
                        )
                    )
                self.session.flush()
        except IntegrityError:
            return

    def categories(self, *, active_only: bool = False) -> list[ExpenseCategory]:
        self.require("read")
        stmt = self.categories_repo.query()
        if active_only:
            stmt = stmt.where(ExpenseCategory.is_active.is_(True))
        rows = self.categories_repo.list(stmt)
        return sorted(rows, key=lambda c: (c.sort_order, c.name.casefold(), c.id))

    def category(self, category_id: str) -> ExpenseCategory:
        self.require("read")
        return self.categories_repo.get(category_id)

    def _clean_category(
        self, raw: Mapping[str, Any], current: ExpenseCategory | None
    ) -> dict[str, Any]:
        errors: dict[str, str] = {}
        values: dict[str, Any] = {}
        if current is None or "name" in raw:
            name = " ".join(str(raw.get("name") or "").split())
            if not name:
                errors["name"] = "expenses.error.required"
            elif len(name) > NAME_MAX:
                errors["name"] = "expenses.error.too_long"
            elif any(
                c.name.casefold() == name.casefold()
                for c in self.categories()
                if current is None or c.id != current.id
            ):
                errors["name"] = "expenses.error.category_taken"
            values["name"] = name
        order = raw.get("sort_order")
        if order is not None and str(order).strip():
            text = str(order).strip()
            if text.isascii() and text.isdigit() and len(text) <= 6 and int(text) <= ORDER_MAX:
                values["sort_order"] = int(text)
            else:
                errors["sort_order"] = "expenses.error.sort_order"
        elif current is None:
            last = max((c.sort_order for c in self.categories()), default=0)
            values["sort_order"] = min(last + 10, ORDER_MAX)
        if raw.get("is_active") is not None:
            values["is_active"] = bool(raw["is_active"])
        if errors:
            raise ValidationFailed(errors)
        return values

    def add_category(self, raw: Mapping[str, Any]) -> ExpenseCategory:
        self.require("create")
        self.ensure_categories()
        obj = self.categories_repo.add(ExpenseCategory(**self._clean_category(raw, None)))
        self.session.flush()
        return obj

    def update_category(self, obj: ExpenseCategory, raw: Mapping[str, Any]) -> ExpenseCategory:
        self.require("update")
        self.categories_repo.update(obj, self._clean_category(raw, obj))
        self.session.flush()
        return obj

    # ---- expenses -----------------------------------------------------------------------

    def get(self, expense_id: str) -> Expense:
        self.require("read")
        return self.repo.get(expense_id)

    def _clean(self, raw: Mapping[str, Any], current: Expense | None) -> dict[str, Any]:
        """The fields of ``raw``; one that is not there keeps its value on a change."""
        errors: dict[str, str] = {}
        values: dict[str, Any] = {}

        def text(name: str) -> str:
            return "" if raw.get(name) is None else str(raw[name]).replace("\r\n", "\n").strip()

        if current is None or "spent_on" in raw:
            day = None
            if not text("spent_on"):
                errors["spent_on"] = "expenses.error.required"
            else:
                try:
                    day = date.fromisoformat(text("spent_on"))
                except ValueError:
                    errors["spent_on"] = "expenses.error.date"
            if day is not None and day > self.ctx.today():
                errors["spent_on"] = "expenses.error.future"
            elif day is not None and day < FIRST_DAY:
                errors["spent_on"] = "expenses.error.date"
            values["spent_on"] = day
        if current is None or "category_id" in raw:
            category = None
            if text("category_id"):
                try:
                    category = self.categories_repo.get(text("category_id"))
                except NotFound:
                    category = None
            # One switched off stays on the expenses that have it, nowhere else.
            kept = category is not None and current is not None
            kept = kept and category.id == current.category_id  # type: ignore[union-attr]
            if category is None or not (category.is_active or kept):
                errors["category_id"] = "expenses.error.category"
            else:
                values["category_id"] = category.id
        if current is None or "amount" in raw:
            amount = parse_money(raw.get("amount"))
            if not text("amount"):
                errors["amount"] = "expenses.error.required"
            elif amount is None or not ZERO < amount <= AMOUNT_MAX:
                errors["amount"] = "expenses.error.amount"
            values["amount"] = amount
        if current is None or "note" in raw:
            if len(text("note")) > NOTE_MAX:
                errors["note"] = "expenses.error.too_long"
            values["note"] = text("note") or None
        if errors:
            raise ValidationFailed(errors)
        return values

    def _checked(
        self, raw: Mapping[str, Any], current: Expense | None, receipt: bytes | None
    ) -> tuple[dict[str, Any], tuple[bytes, str] | None]:
        """The clean values and the re-encoded scan; every error of both at once."""
        errors: dict[str, str] = {}
        values: dict[str, Any] = {}
        scan = None
        try:
            values = self._clean(raw, current)
        except ValidationFailed as exc:
            errors.update(exc.errors)
        if receipt is not None:
            try:
                scan = self.check_receipt(receipt)
            except ValidationFailed as exc:
                errors.update(exc.errors)
        if errors:
            raise ValidationFailed(errors)
        return values, scan

    def add(self, raw: Mapping[str, Any], receipt: bytes | None = None) -> Expense:
        self.require("create")
        values, scan = self._checked(raw, None, receipt)
        obj = self.repo.add(Expense(currency=self.currency, **values))
        if scan is not None:
            obj.receipt_key = self._store(scan)
        self.session.flush()
        return obj

    def update(
        self,
        obj: Expense,
        raw: Mapping[str, Any],
        receipt: bytes | None = None,
        *,
        remove_receipt: bool = False,
    ) -> Expense:
        self.require("update")
        values, scan = self._checked(raw, obj, receipt)
        self.repo.update(obj, values)
        if scan is not None or remove_receipt:
            delete_after_commit(self.session, current_storage(), [obj.receipt_key])
            obj.receipt_key = self._store(scan) if scan is not None else None
        self.session.flush()
        return obj

    def delete(self, obj: Expense) -> None:
        """Administrators only; the expense goes to the deleted records with its scan."""
        self.require("delete")
        self.repo.soft_delete(obj)
        self.session.flush()

    # ---- the receipt ----------------------------------------------------------------------

    @staticmethod
    def check_receipt(data: bytes) -> tuple[bytes, str]:
        """A picture (re-encoded, without its metadata) or a PDF within the size limit."""
        return document(data, max_mb=storage_settings().max_upload_mb, field=RECEIPT)

    def _store(self, scan: tuple[bytes, str]) -> str:
        content, ext = scan
        key = new_key(self.ctx.club_id, AREA, ext)
        try:
            put_for_row(self.session, current_storage(), key, content)
        except ValidationFailed as exc:  # the disk is full: say it next to the field
            raise ValidationFailed({RECEIPT: next(iter(exc.errors.values()))}) from exc
        return key

    # ---- the month --------------------------------------------------------------------------

    def rows(self, first: date, f: ExpenseFilter = EVERYTHING) -> Sequence[Expense]:
        """The month's expenses that match, the newest first."""
        self.require("read")
        stmt = self.repo.query().where(
            Expense.spent_on >= first, Expense.spent_on < add_months(first, 1)
        )
        if f.categories:
            stmt = stmt.where(Expense.category_id.in_(f.categories))
        if f.receipt:
            has = Expense.receipt_key.is_not(None)
            stmt = stmt.where(has if f.receipt == "yes" else ~has)
        low, high = f.amount
        if low is not None:
            stmt = stmt.where(Expense.amount >= low)
        if high is not None:
            stmt = stmt.where(Expense.amount <= high)
        rows = self.repo.list(
            stmt.order_by(Expense.spent_on.desc(), Expense.created_at.desc(), Expense.id.desc())
        )
        if not f.q:
            return rows
        terms = words(f.q)
        return [e for e in rows if terms and matches(terms, e.category.name, e.note)]

    def total(self, rows: Sequence[Expense]) -> Decimal:
        return sum((Decimal(e.amount) for e in rows if e.currency == self.currency), ZERO)

    def month(self, first: date, f: ExpenseFilter = EVERYTHING) -> Month:
        out = Month(first, self.currency, list(self.rows(first, f)))
        out.total = self.total(out.rows)
        out.previous = self.total(self.rows(add_months(first, -1), f))
        out.foreign = sum(1 for e in out.rows if e.currency != self.currency)
        sums: dict[str, CategoryTotal] = {}
        for e in out.rows:
            if e.currency == self.currency:
                line = sums.setdefault(e.category_id, CategoryTotal(e.category, ZERO))
                line.amount += Decimal(e.amount)
        out.by_category = sorted(
            sums.values(), key=lambda c: (-c.amount, c.category.name.casefold())
        )
        return out

    # ---- export ----------------------------------------------------------------------------

    def export_csv(self, first: date, f: ExpenseFilter, t: Any) -> bytes:
        """The month's expenses, the oldest first (UTF-8 BOM, ``;``, CRLF); audited."""
        self.require("read")
        self.require("export")
        rows = list(reversed(self.rows(first, f)))
        buf = io.StringIO()
        w = csv.writer(buf, delimiter=";", lineterminator="\r\n")
        header = ("spent_on", "category_id", "amount", "currency", "note", "receipt_key")
        w.writerow([csv_safe(t.gettext(f"expenses.field.{k}")) for k in header])
        for e in rows:
            cells = (
                e.spent_on.strftime("%d.%m.%Y"),
                e.category.name,
                f"{Decimal(e.amount):.2f}".replace(".", ","),
                e.currency,
                e.note or "",
                t.gettext("common.yes" if e.receipt_key else "common.no"),
            )
            w.writerow([csv_safe(c) for c in cells])
        record(
            self.session,
            "export",
            "expense",
            summary=f"expenses.csv month={month_key(first)} rows={len(rows)}",
        )
        return ("\ufeff" + buf.getvalue()).encode("utf-8")
