"""The basket of an account: what somebody has chosen and not asked for yet.

It is the account's own (the staff and the cabinets alike), reserves nothing and shows the
price of now. An order made of it is several rows of ``ShopOrder`` with one ``basket_id``
(``ShopService.place``, ``CabinetShop.place``); the rows of the basket are gone then.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from decimal import Decimal
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.core.context import ClubContext
from app.core.db import begin_write, savepoint
from app.core.errors import ValidationFailed
from app.core.tenancy import NotFound
from app.modules.shop.models import OUT, ShopBasketLine, ShopItem, ShopOrder, ShopSize
from app.modules.shop.stock import choice_errors, row_named

LINES_MAX = 10
QUANTITY = "quantity."  # the fields of the page of a basket: + the id of the line


@dataclass(frozen=True)
class Asked:
    """One thing somebody asks for."""

    item: ShopItem
    size: str
    quantity: int


@dataclass(frozen=True)
class BasketLine:
    id: str
    item: ShopItem
    size: str
    quantity: int
    error: str | None  # an i18n key: why it cannot be asked for now

    @property
    def total(self) -> Decimal | None:
        return self.item.price * self.quantity if self.item.price is not None else None

    @property
    def asked(self) -> Asked:
        return Asked(self.item, self.size, self.quantity)


def clean_quantity(raw: Any, most: int) -> int | None:
    """From 1 to ``most``; empty: one. None when it is no such number."""
    try:
        quantity = 1 if raw in (None, "") else int(str(raw))
    except ValueError:
        return None
    return quantity if 1 <= quantity <= most else None


def problems(item: ShopItem, size: str, quantity: int | None, bad_quantity: str) -> dict[str, str]:
    """Why this cannot be asked for now, for the staff and from a cabinet alike."""
    errors = {} if quantity is not None else {"quantity": bad_quantity}
    if not item.is_active or item.deleted_at is not None or item.state == OUT:
        return {**errors, "item_id": "shop.error.unavailable"}
    return {**choice_errors(item, size, quantity or 1), **errors}


def order_row(
    asked: Asked,
    *,
    athlete_id: str | None,
    note: str | None,
    customer: str | None = None,
    basket_id: str | None = None,
) -> ShopOrder:
    """The order of one thing: its name and price as they are now."""
    item = asked.item
    return ShopOrder(
        item_id=item.id,
        item_name=item.name,
        athlete_id=athlete_id,
        customer=customer,
        size=asked.size or None,
        size_id=getattr(row_named(item, asked.size), "id", None),
        quantity=asked.quantity,
        price=item.price,
        currency=item.currency,
        note=note,
        basket_id=basket_id,
    )


def totals(parts: Sequence[tuple[Decimal | None, str]]) -> list[tuple[Decimal, str]]:
    """The sums by currency; what has no price is not in them."""
    sums: dict[str, Decimal] = {}
    for amount, currency in parts:
        if amount is not None:
            sums[currency] = sums.get(currency, Decimal("0.00")) + amount
    return [(amount, currency) for currency, amount in sums.items()]


def with_line(errors: dict[str, str]) -> dict[str, str]:
    """A page has one place for what is wrong with the lines ("lines.2")."""
    if any(key.startswith("lines.") for key in errors):
        return {"basket": "shop.error.basket_line", **errors}
    return errors


def typed_quantities(form: Mapping[str, Any]) -> dict[str, str]:
    """The numbers typed on the page of a basket, by the id of the line."""
    return {k.removeprefix(QUANTITY): str(v) for k, v in form.items() if k.startswith(QUANTITY)}


def seen_lines(lines: Sequence[BasketLine]) -> str:
    """What a page of a basket showed: the things and their prices."""
    return "|".join(f"{x.id}:{x.item.price}:{x.item.currency}" for x in lines)


class Basket:
    def __init__(self, session: Session, ctx: ClubContext, most: int, bad_quantity: str) -> None:
        """``most``: how many of one thing this account may ask for; ``bad_quantity``: what
        it is told otherwise."""
        self.session = session
        self.ctx = ctx
        self.most = most
        self.bad_quantity = bad_quantity

    def _own(self) -> Any:
        return select(ShopBasketLine).where(
            ShopBasketLine.club_id == self.ctx.club_id,
            ShopBasketLine.user_id == self.ctx.actor.user_id,
        )

    def count(self) -> int:
        """How many different things lie in it."""
        own = self._own().subquery()
        return int(self.session.scalar(select(func.count()).select_from(own)) or 0)

    def lines(self) -> list[BasketLine]:
        rows = self.session.execute(
            self._own()
            .add_columns(ShopItem, ShopSize)
            .join(ShopItem, ShopItem.id == ShopBasketLine.item_id)
            .join(ShopSize, ShopSize.id == ShopBasketLine.size_id)
            .order_by(ShopBasketLine.created_at, ShopBasketLine.id)
        ).all()
        out = []
        for line, item, size in rows:
            if size.deleted_at is not None:  # taken off the item since
                found = {"size": "shop.error.size_out"}
            else:
                found = problems(item, size.name, line.quantity, self.bad_quantity)
            error = next(iter(found.values()), None)
            out.append(BasketLine(line.id, item, size.name, line.quantity, error))
        return out

    def _line(self, line_id: str) -> ShopBasketLine:
        found = self.session.scalar(self._own().where(ShopBasketLine.id == line_id))
        if found is None:
            raise NotFound(f"ShopBasketLine {line_id}")
        return found  # type: ignore[no-any-return]

    def add(self, item: ShopItem, size: str, raw_quantity: Any) -> None:
        """One more thing; what is there already gets more pieces."""
        size = " ".join(size.split())
        row = row_named(item, size)
        known = (
            self.session.scalar(self._own().where(ShopBasketLine.size_id == row.id))
            if row is not None
            else None
        )
        more = clean_quantity(raw_quantity, self.most)
        quantity = more
        if more is not None and known is not None:
            quantity = clean_quantity(known.quantity + more, self.most)
        errors = problems(item, size, quantity, self.bad_quantity)
        if not errors and known is None and self.count() >= LINES_MAX:
            errors["item_id"] = "shop.error.basket_full"
        if errors:
            raise ValidationFailed(errors)
        assert row is not None and quantity is not None
        if known is not None:
            known.quantity = quantity
            self.session.flush()
            return
        try:
            with savepoint(self.session):
                self.session.add(
                    ShopBasketLine(
                        club_id=self.ctx.club_id,
                        user_id=self.ctx.actor.user_id,
                        item_id=item.id,
                        size_id=row.id,
                        quantity=quantity,
                    )
                )
                self.session.flush()
        except IntegrityError:
            return  # the same tap sent twice: it is there

    def change(self, quantities: Mapping[str, Any]) -> None:
        """The numbers typed on the page, by line; a line that is gone is passed over."""
        for line in self._locked():
            if line.id in quantities:
                quantity = clean_quantity(quantities[line.id], self.most)
                if quantity is None:
                    raise ValidationFailed({"basket": self.bad_quantity})
                line.quantity = quantity
        self.session.flush()

    def _locked(self) -> list[ShopBasketLine]:
        """The lines as they are now; the same basket sent twice waits here."""
        begin_write(self.session)
        stmt = self._own().order_by(ShopBasketLine.id).with_for_update()
        return list(self.session.scalars(stmt.execution_options(populate_existing=True)))

    def remove(self, line_id: str) -> None:
        self.session.delete(self._line(line_id))
        self.session.flush()

    def take(self, quantities: Mapping[str, Any], seen: str | None = None) -> list[Asked]:
        """Everything out of the basket, to make an order of it. Refused as long as
        something in it cannot be had, or when it is not what the page showed (``seen``):
        nobody orders at a price they have not read."""
        self.change(quantities)
        rows = {row.id: row for row in self._locked()}
        lines = [x for x in self.lines() if x.id in rows]
        if not lines:
            raise ValidationFailed({"basket": "shop.error.basket_empty"})
        if seen is not None and seen != seen_lines(lines):
            raise ValidationFailed({"basket": "shop.error.basket_changed"})
        if any(line.error for line in lines):
            raise ValidationFailed({"basket": "shop.error.basket_line"})
        for line in lines:
            self.session.delete(rows[line.id])
        self.session.flush()
        return [line.asked for line in lines]
