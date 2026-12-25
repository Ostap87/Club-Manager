"""The number left of each size: receiving goods, correcting the number, what an order
takes and gives back, the names of the sizes, the table of sizes.

* The number is what lies free. An order takes its quantity when the goods are put aside
  for it ("ready") or given out at once ("issued"), and gives it back when it leaves these
  two: a new request reserves nothing.
* Whoever changes a number first takes the item's row (``StockBook.lock``) and reads the
  numbers again, so two at once wait for each other; the table refuses a number below zero.
* An item that nobody counts (``ShopItem.count_stock`` is off) is never taken from.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from datetime import date, timedelta
from typing import Any, cast

from sqlalchemy import Select, select
from sqlalchemy.orm import Session

from app.core.context import ClubContext
from app.core.db import begin_write, utcnow
from app.core.errors import ValidationFailed
from app.core.tenancy import NotFound
from app.modules.shop.models import (
    IN_STOCK,
    OUT,
    TO_ORDER,
    ShopItem,
    ShopOrder,
    ShopSize,
    ShopStockMove,
)

AVAILABILITY = (IN_STOCK, TO_ORDER, OUT)
HOLDS = ("ready", "issued")  # statuses in which an order holds what it took
STOCK_MAX = 9999
REASON_MAX = 200
SIZE_MAX, SIZES, SIZES_TEXT_MAX = 20, 20, 200
CHART = ("height", "weight", "ounces")
CHART_MAX = 40
AHEAD = timedelta(days=730)  # a day of arrival later than this is a slip of the finger
MOVES_SHOWN = 50


@dataclass(frozen=True)
class SizeView:
    """A size as somebody who chooses sees it."""

    row: ShopSize
    state: str
    # The day the club promises; None: not awaited, no day, or the day is over.
    expected: date | None
    late: date | None  # the day that is over, for the staff

    @property
    def name(self) -> str:
        return self.row.name


def size_views(item: ShopItem, today: date) -> list[SizeView]:
    views = []
    for row in item.size_rows:
        state = row.state(item)
        day = row.expected(item) if state == TO_ORDER else None
        ahead = day is not None and day >= today
        views.append(SizeView(row, state, day if ahead else None, None if ahead else day))
    return views


def clean_number(raw: Any, most: int = STOCK_MAX) -> int | None:
    """A typed whole number from 0 to ``most``; None when it is not one."""
    text = str(raw).strip()
    if not (text.isascii() and text.isdigit()) or len(text) > 9:
        return None
    number = int(text)
    return number if number <= most else None


def clean_names(raw: Any) -> list[str]:
    """The names of the sizes, each once: a list, or a line with commas. ValueError when
    there are too many, one is too long or two differ only in capital letters."""
    if isinstance(raw, (list, tuple)):
        raw = ",".join(str(s) for s in raw)
    names = list(
        dict.fromkeys(
            " ".join(s.split()) for s in str(raw or "").replace(";", ",").split(",") if s.strip()
        )
    )
    if (
        len(names) > SIZES
        or len({s.casefold() for s in names}) < len(names)
        or any(len(s) > SIZE_MAX for s in names)
        or len(", ".join(names)) > SIZES_TEXT_MAX
    ):
        raise ValueError
    return names


def clean_day(raw: Any, kept: date | None, today: date) -> date | None:
    """About when goods should arrive: not over and not years ahead, unless it is the day
    kept already (a form with an old day is still saved). ValueError when it is no day."""
    if raw in (None, ""):
        return None
    if isinstance(raw, date):
        day = raw
    else:
        text = str(raw).strip()
        if len(text) == 10 and text[2] == text[5] == ".":
            text = f"{text[6:]}-{text[3:5]}-{text[:2]}"
        day = date.fromisoformat(text)
    if day != kept and not today <= day <= today + AHEAD:
        raise ValueError(day)
    return day


def item_lock(item_id: str, club_id: str) -> Select[tuple[ShopItem]]:
    """The row all the numbers of an item wait for. Rows that refer to the item (a new
    request) are not held up."""
    return (
        select(ShopItem)
        .where(ShopItem.id == item_id, ShopItem.club_id == club_id)
        .with_for_update(key_share=True, of=ShopItem)
        .execution_options(populate_existing=True)
    )


def clean_note(raw: Any) -> str | None:
    note = " ".join(str(raw or "").split())
    if len(note) > REASON_MAX:
        raise ValidationFailed({"note": "shop.error.reason_long"})
    return note or None


class StockBook:
    """The sizes of the club's items and their numbers. Rights are the caller's."""

    def __init__(self, session: Session, ctx: ClubContext) -> None:
        self.session = session
        self.ctx = ctx

    def lock(self, item_id: str) -> ShopItem:
        """The item with its sizes as they are now; whoever else changes its numbers waits
        until this transaction ends."""
        begin_write(self.session)
        item = self.session.scalar(item_lock(item_id, self.ctx.club_id))
        if item is None:
            raise NotFound(f"ShopItem {item_id}")
        return cast(ShopItem, item)

    def lock_many(self, item_ids: Iterable[str]) -> None:
        """The same for several items, always in one order: two who need the same items
        wait for each other's end and never for each other."""
        begin_write(self.session)
        for item_id in sorted(set(item_ids)):
            self.lock(item_id)

    @staticmethod
    def size(item: ShopItem, size_id: str) -> ShopSize:
        found = next((s for s in item.size_rows if s.id == size_id), None)
        if found is None:
            raise NotFound(f"ShopSize {size_id}")
        return found

    def _move(
        self,
        size: ShopSize,
        delta: int,
        kind: str,
        *,
        note: str | None = None,
        order: ShopOrder | None = None,
    ) -> None:
        size.stock += delta
        self.session.add(
            ShopStockMove(
                club_id=self.ctx.club_id,
                item_id=size.item_id,
                size_id=size.id,
                size_name=size.name,
                kind=kind,
                delta=delta,
                after=size.stock,
                note=note,
                order_id=order.id if order is not None else None,
            )
        )
        self.session.flush()

    # ---- the names ----------------------------------------------------------------------

    @staticmethod
    def _matched(
        item: ShopItem, names: Sequence[str]
    ) -> tuple[dict[str, ShopSize], list[ShopSize]]:
        """Which row each name keeps, and the rows no name keeps. A name typed in other
        letters ("s" for "S") keeps its row."""
        left = {s.name: s for s in item.size_rows}
        kept = {n: left.pop(n) for n in names if n in left}
        for n in names:
            if n not in kept:
                other = next((k for k in left if k.casefold() == n.casefold()), None)
                if other is not None:
                    kept[n] = left.pop(other)
        return kept, list(left.values())

    def holds_goods(self, item: ShopItem, names: Sequence[str]) -> bool:
        """Whether ``names`` would drop a size that still has a number left."""
        _, dropped = self._matched(item, list(names) or [""])
        return item.count_stock and any(s.stock > 0 for s in dropped)

    def loses(self, item: ShopItem, names: Sequence[str]) -> list[str]:
        """The sizes that ``names`` would drop together with something recorded about
        them: a number (also one nobody counts now), a day, a line of the table."""
        _, dropped = self._matched(item, list(names) or [""])
        return [
            s.name
            for s in dropped
            if s.name
            and (s.stock or s.expected_on or s.availability or any(getattr(s, c) for c in CHART))
        ]

    def set_names(self, item: ShopItem, names: Sequence[str]) -> None:
        """Make the rows follow the names: new ones are added, the others keep what they
        have, those not named go."""
        names = list(names) or [""]
        kept, dropped = self._matched(item, names)
        for row in dropped:
            row.deleted_at = utcnow()
            row.deleted_by = self.ctx.actor.user_id
        self.session.flush()  # before a new row may take a name that was given up
        for n, name in enumerate(names):
            row = kept.get(name)
            if row is None:
                self.session.add(
                    ShopSize(club_id=self.ctx.club_id, item_id=item.id, name=name, position=n)
                )
            else:
                row.name, row.position = name, n
        self.session.flush()
        self.session.expire(item, ["size_rows"])

    # ---- the staff ----------------------------------------------------------------------

    def _counted(self, item_id: str) -> ShopItem:
        item = self.lock(item_id)
        if not item.count_stock:
            raise ValidationFailed({"_": "shop.error.not_counted"})
        return item

    def arrived(
        self, item: ShopItem, came: Sequence[ShopSize], *, keep_item_day: bool = False
    ) -> None:
        """The goods of these sizes are here: the day they were expected is over, so that
        nobody is promised it again when they are sold out."""
        if not came:
            return
        for size in came:
            size.expected_on = None
        waits = [
            s
            for s in item.size_rows
            if s.stock == 0 and s.expected_on is None and s.availability != OUT
        ]
        if not waits and not keep_item_day:
            item.expected_on = None  # nobody waits for the day of the item any more
        self.session.flush()

    def receive(self, item_id: str, numbers: Mapping[str, Any], note: Any = None) -> int:
        """Goods arrived: add to the sizes named by id; how many in all. The day they were
        expected is over for the sizes that came."""
        item = self._counted(item_id)
        said = clean_note(note)
        come: list[tuple[ShopSize, int]] = []
        for size_id, raw in numbers.items():
            if raw in (None, ""):
                continue
            size = self.size(item, size_id)
            number = clean_number(raw)
            if number is None or size.stock + number > STOCK_MAX:
                raise ValidationFailed({"numbers": "shop.error.stock_number"})
            if number:
                come.append((size, number))
        if not come:
            raise ValidationFailed({"numbers": "shop.error.nothing_received"})
        for size, number in come:
            self._move(size, number, "received", note=said)
        self.arrived(item, [size for size, _ in come])
        self.session.flush()
        return sum(n for _, n in come)

    def correct(
        self, item_id: str, size_id: str, number: Any, reason: Any, was: Any = None
    ) -> ShopSize:
        """Set the number to what was counted, with the reason. ``was``: the number the
        person saw; when it is another one by now, nothing is changed."""
        item = self._counted(item_id)
        size = self.size(item, size_id)
        note = clean_note(reason)
        errors = {}
        new = clean_number(number)
        if new is None:
            errors["number"] = "shop.error.stock_number"
        if note is None:
            errors["note"] = "shop.error.reason"
        if errors:
            raise ValidationFailed(errors)
        if was not in (None, "") and str(was) != str(size.stock):
            raise ValidationFailed({"number": "shop.error.stock_changed"})
        assert new is not None
        if new != size.stock:
            self._move(size, new - size.stock, "corrected", note=note)
        return size

    def describe(self, item_id: str, size_id: str, raw: Mapping[str, Any]) -> ShopSize:
        """The name of a size, what is said about it apart from the item, the day it is
        expected, its line in the table of sizes: the fields that are sent."""
        item = self.lock(item_id)
        size = self.size(item, size_id)
        errors: dict[str, str] = {}
        values: dict[str, Any] = {}
        name = " ".join(str(raw.get("name") or "").split())
        # The form sends the name always: one that stays is not judged again (sizes of old
        # versions may differ in capitals only).
        if raw.get("name") is not None and size.name and name != size.name:
            others = {s.name.casefold() for s in item.size_rows if s is not size}
            if not name or len(name) > SIZE_MAX or "," in name or ";" in name:
                errors["name"] = "shop.error.size_name"
            elif name.casefold() in others:
                errors["name"] = "shop.error.size_twice"
            elif len(", ".join([name, *(s.name for s in item.size_rows if s is not size)])) > (
                SIZES_TEXT_MAX
            ):
                errors["name"] = "shop.error.sizes"
            values["name"] = name
        if "availability" in raw:
            said = raw["availability"] or None
            if said is not None and said not in AVAILABILITY:
                errors["availability"] = "shop.error.availability"
            values["availability"] = said
        if "expected_on" in raw:
            try:
                values["expected_on"] = clean_day(
                    raw["expected_on"], size.expected_on, self.ctx.today()
                )
            except ValueError:
                errors["expected_on"] = "shop.error.expected_on"
        for key in CHART:
            if key in raw:
                text = " ".join(str(raw[key] or "").split())
                if len(text) > CHART_MAX:
                    errors["chart"] = "shop.error.chart_long"
                values[key] = text or None
        if errors:
            raise ValidationFailed(errors)
        for key, value in values.items():
            setattr(size, key, value)
        self.session.flush()
        return size

    # ---- orders -------------------------------------------------------------------------

    def move_with(self, order: ShopOrder, status: str) -> None:
        """What a new ``status`` of a locked order does to the number: put aside or given
        out takes, anything else gives back. ``ValidationFailed`` when there are not so
        many."""
        if status in HOLDS and order.status not in HOLDS:
            self._take(order)
        elif status not in HOLDS and order.stock_taken:
            self._give_back(order)

    def _take(self, order: ShopOrder) -> None:
        if order.item_id is None:
            return
        item = self.lock(order.item_id)
        size = self.of_order(item, order)
        if not item.count_stock:
            return
        if size is None:  # taken off the item since: nothing to take from, and it is said
            raise ValidationFailed({"status": "shop.error.size_gone"})
        if size.stock < order.quantity:
            raise ValidationFailed({"status": "shop.error.stock_short"})
        order.size_id = size.id
        order.stock_taken = order.quantity
        self._move(size, -order.quantity, "taken", order=order)

    def _give_back(self, order: ShopOrder) -> None:
        number, order.stock_taken = order.stock_taken, 0
        if order.item_id is None:
            return
        item = self.lock(order.item_id)
        size = self.of_order(item, order)
        if size is None and order.size_id is not None:
            # The size was taken off the item meanwhile: it comes back with the goods, or
            # they go to the one that was added under its name since.
            gone = self.session.get(ShopSize, order.size_id)
            if gone is not None:
                name = gone.name.casefold()
                size = next((s for s in item.size_rows if s.name.casefold() == name), None)
                named = bool(item.size_list)
                if size is None and not named:
                    size = item.size_rows[0]  # the item has one size now: the goods are it
                elif size is None and name:
                    size = gone
                    size.deleted_at = size.deleted_by = None
                elif size is None:
                    # It had no sizes then and has them now: nobody knows which one this
                    # is. The number stays, the history says what to add by hand.
                    self._move(gone, 0, "unplaced", note=str(number), order=order)
        if size is not None:
            self._move(size, number, "returned", order=order)
            self.session.expire(item, ["size_rows"])

    @staticmethod
    def of_order(item: ShopItem, order: ShopOrder) -> ShopSize | None:
        """The live row the order is about: by its id, else (the size was taken off and
        added again) by the name."""
        by_id = next((s for s in item.size_rows if s.id == order.size_id), None)
        name = (order.size or "").casefold()
        return by_id or next((s for s in item.size_rows if s.name.casefold() == name), None)

    # ---- reading ------------------------------------------------------------------------

    def moves(self, item: ShopItem, limit: int = MOVES_SHOWN) -> list[ShopStockMove]:
        """What changed the numbers of an item, the newest first."""
        return list(
            self.session.scalars(
                select(ShopStockMove)
                .where(
                    ShopStockMove.club_id == self.ctx.club_id,
                    ShopStockMove.item_id == item.id,
                )
                .order_by(ShopStockMove.created_at.desc(), ShopStockMove.id.desc())
                .limit(limit)
            )
        )


def choice_errors(item: ShopItem, size_name: str, quantity: int) -> dict[str, str]:
    """Whether this size and this many can be asked for now, by the staff and from a
    cabinet alike."""
    names = item.size_list
    if names and size_name not in names:
        return {"size": "shop.error.size"}
    if not names and size_name:
        return {"size": "shop.error.no_sizes"}
    row = row_named(item, size_name)
    if row is None or row.state(item) == OUT:
        return {
            "size" if names else "item_id": "shop.error.size_out"
            if names
            else "shop.error.unavailable"
        }
    if item.count_stock and quantity > row.stock and not row.awaits_more(item):
        return {"quantity": "shop.error.not_so_many"}
    return {}


def row_named(item: ShopItem, name: str) -> ShopSize | None:
    return next((s for s in item.size_rows if s.name == name), None)
