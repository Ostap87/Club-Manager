"""The catalogue and the order requests: validation, who sees which orders, statuses.

Catalogue: everybody with ``shop.item`` read sees the items on offer; the write level
manages them. Nothing is deleted: an item is taken off the catalogue.

Orders: an administrator sees all of them; a coach sees the orders they recorded and
those of the athletes in their member clubs. ``shop.order`` write records an order and
moves it along: new -> ordered -> ready -> issued (or cancelled); what that does to the
number left is in ``stock.py``, the payment in ``payment.py``. Things ordered together
(``basket_id``) are shown as one order and can be moved along together, or each alone.
"""

from __future__ import annotations

import hashlib
import re
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import UTC, date
from decimal import Decimal
from typing import Any, cast

from sqlalchemy import Select, func, or_, select
from sqlalchemy.orm import Session

from app.core.clock import club_timezone
from app.core.context import ClubContext
from app.core.db import after_commit, after_rollback, begin_write, utcnow
from app.core.errors import ValidationFailed
from app.core.events.bus import bus
from app.core.ids import new_id
from app.core.models import Role, User, UserClub
from app.core.money import CURRENCIES, parse_money
from app.core.rbac.service import PermissionService
from app.core.search import matches, words
from app.core.storage import Storage, delete_after_commit, new_key
from app.core.storage.images import ProcessedImage, square_photo
from app.core.tenancy import NotFound, TenantRepository
from app.modules.athletes.finding import people_and_things
from app.modules.athletes.models import Athlete, AthleteStatus
from app.modules.athletes.queries import scoped
from app.modules.portal.minors import MinorMarks, sent_by_minor
from app.modules.shop.basket import (
    LINES_MAX,
    Asked,
    Basket,
    clean_quantity,
    order_row,
    problems,
    totals,
)
from app.modules.shop.events import OrderRequested, OrdersReady
from app.modules.shop.models import ShopItem, ShopOrder
from app.modules.shop.payment import clean_payment
from app.modules.shop.payment import flag as _flag
from app.modules.shop.stock import (
    AVAILABILITY,
    StockBook,
    clean_day,
    clean_names,
)

ITEM = "shop.item"
ORDER = "shop.order"
CATEGORIES = (
    "kimono",
    "belt",
    "rashguard",
    "shorts",
    "gloves",
    "protection",
    "merch",
    "other",
)
STATUSES = ("new", "ordered", "ready", "issued", "cancelled")
OPEN = ("new", "ordered", "ready")  # still to be handled
NAME_MAX, DESCRIPTION_MAX, NOTE_MAX = 160, 2000, 500
QUANTITY_MAX = 99
PAGE = 300  # orders returned by the API at once
PRICE_MAX = Decimal("9999999.99")
CODE = re.compile(r"[A-Z0-9][A-Z0-9._-]{0,39}")


def clean_code(raw: Any) -> str | None:
    """The item's code as kept (upper case), None when empty; ValueError when it is not
    a code."""
    code = str(raw or "").strip().upper()
    if not code:
        return None
    if not CODE.fullmatch(code):
        raise ValueError(code)
    return code


@dataclass(frozen=True)
class PreparedPhoto:
    """A photo that went through ``square_photo`` already, with the SHA-256 of the file
    it was made from: the import checks a file once and saves what it got."""

    image: ProcessedImage
    sha256: str


def discard_on_rollback(
    session: Session, storage: Storage, keys: Sequence[str]
) -> Callable[[], None]:
    """Remove files written for rows that never made it into the database: when the
    transaction they belong to, or the savepoint they were written in, is rolled back.
    After the commit of the outermost transaction they stay (the release of a savepoint
    is not that commit; see ``app.core.db.after_rollback``). The returned function
    removes them at once (for a failure the caller sees itself)."""
    state = {"settled": False}

    def discard() -> None:
        if state["settled"]:
            return
        state["settled"] = True
        for key in keys:
            storage.delete(key)

    def keep() -> None:
        state["settled"] = True

    after_rollback(session, discard)
    after_commit(session, keep)
    return discard


def order_lock(order_id: str) -> Select[tuple[ShopOrder]]:
    return (
        select(ShopOrder)
        .where(ShopOrder.id == order_id)
        .with_for_update()
        .execution_options(populate_existing=True)
    )


def can_be_ordered_for(athlete: Athlete) -> bool:
    """Whom an order can be made for, on the staff's pages and in the cabinet alike: an
    athlete who trains now (not one who paused or left)."""
    return athlete.status == AthleteStatus.ACTIVE.value


class _ItemRepo(TenantRepository[ShopItem]):
    model = ShopItem


class _OrderRepo(TenantRepository[ShopOrder]):
    model = ShopOrder


@dataclass(frozen=True)
class OrderRow:
    order: ShopOrder
    athlete: Athlete | None  # None: not an athlete, or one the viewer may not see
    item_open: bool = False  # the viewer can open the item's page
    # The name of the account that asked from a personal cabinet; None: recorded by the staff.
    from_cabinet: str | None = None
    # How many of the size lie free, while the order still waits for its own; None: it has
    # them, it is over, or nobody counts.
    left: int | None = None
    marks: MinorMarks | None = field(default=None, repr=False, compare=False)  # of the list

    @property
    def was(self) -> str:
        return seen_as([self.order])

    @property
    def by_minor(self) -> bool:
        """Asked by the athlete's own account while under 18 (``portal.minors``)."""
        if not self.from_cabinet:
            return False
        return self.marks.has(self.order) if self.marks else sent_by_minor(self.order)


def live[T](orders: Sequence[T]) -> list[T]:
    """Without what was cancelled, unless all of it was."""
    found: list[Any] = [o for o in cast(Any, orders) if o.status != "cancelled"]
    return found or list(orders)


def is_paid(orders: Sequence[Any]) -> bool:
    return all(o.paid for o in live(orders))


@dataclass(frozen=True)
class FoundGroup:
    """What was ordered together (or alone), as a list looks for it."""

    key: str  # of the basket, or of the only order
    statuses: frozenset[str]

    def on_tab(self, tab: str) -> bool:
        """``tab``: a status, ``open`` (still to be handled) or ``all``."""
        if tab == "open":
            return not self.statuses.isdisjoint(OPEN)
        return tab == "all" or tab in self.statuses


@dataclass(frozen=True)
class OrderGroup:
    """What was ordered together (or one thing ordered alone), as the pages show it."""

    rows: list[OrderRow]

    @property
    def head(self) -> OrderRow:
        return self.rows[0]

    @property
    def orders(self) -> list[ShopOrder]:
        return [r.order for r in self.rows]

    @property
    def live(self) -> list[ShopOrder]:
        """Without what was cancelled, unless all of it was."""
        return live(self.orders)

    @property
    def totals(self) -> list[tuple[Decimal, str]]:
        return totals([(o.total, o.currency) for o in self.live])

    @property
    def paid(self) -> bool:
        return is_paid(self.orders)

    @property
    def due(self) -> list[tuple[Decimal, str]]:
        """What is still to be paid."""
        return totals([(o.total, o.currency) for o in self.live if not o.paid])

    @property
    def unpriced(self) -> bool:
        """Something in it has no price: the sum is not all of it."""
        return any(o.total is None for o in self.live)

    @property
    def due_unpriced(self) -> bool:
        return any(o.total is None for o in self.live if not o.paid)

    @property
    def paid_apart(self) -> bool:
        """Its things were not paid all at once and the same way: each says its own."""
        return len({(o.paid, o.paid_on, o.paid_method) for o in self.live}) > 1

    @property
    def paid_undated(self) -> bool:
        return any(o.paid and o.paid_on is None for o in self.live)

    @property
    def state(self) -> str:
        """Its state as one word: what is the least far along."""
        return min((o.status for o in self.live), key=STATUSES.index)

    @property
    def steps(self) -> list[str]:
        """What can be done next with one tap, the likeliest first."""
        found = {o.status for o in self.orders}
        if "ready" in found and not found & {"new", "ordered"}:
            return ["issued"]
        steps = ["issued"] if "ready" in found else []
        if found & {"new", "ordered"}:
            steps.append("ready")
        if "new" in found:
            steps.append("ordered")
        return steps

    @property
    def was(self) -> str:
        return seen_as(self.orders)


def seen_as(orders: Sequence[ShopOrder]) -> str:
    """What the page showed of each of them, in the order of their ids: how far it was and
    its payment, whole. A page made before somebody else's change is told apart."""
    return ",".join(f"{o.status}:{payment_seen(o)}" for o in sorted(orders, key=lambda o: o.id))


def payment_seen(o: ShopOrder) -> str:
    """All that a form can write over: paid or not, the day, the way and the price."""
    price = "" if o.price is None else f"{o.price:.2f}"
    return f"{int(o.paid)}/{o.paid_on or ''}/{o.paid_method or ''}/{price}"


def _changed_since(order: ShopOrder, raw: Mapping[str, Any]) -> bool:
    """Somebody changed what ``raw`` is about to write over since its page was made. The
    status always counts; the payment and the price only when one of them is written, or
    when the order is cancelled: the money of a cancelled one is no income. A page of
    before 1.5.1 says the status alone: it writes no payment and cancels nothing paid."""
    if raw.get("was") in (None, ""):
        return False
    status, told, payment = str(raw["was"]).partition(":")
    if status != order.status:
        return True
    if any(raw.get(k) is not None for k in ("paid", "paid_on", "paid_method", "price")):
        return payment != payment_seen(order)
    if raw.get("status") == "cancelled" != order.status:
        return payment != payment_seen(order) if told else order.paid
    return False


class ShopService:
    def __init__(
        self,
        session: Session,
        ctx: ClubContext,
        perms: PermissionService,
        storage: Storage | None = None,
        max_upload_mb: int = 15,
    ) -> None:
        self.session = session
        self.ctx = ctx
        self.perms = perms
        self.storage = storage
        self.max_upload_mb = max_upload_mb
        self.items_repo = _ItemRepo(session, ctx)
        self.orders_repo = _OrderRepo(session, ctx)
        self.stock = StockBook(session, ctx)

    def can_manage(self) -> bool:
        return self.perms.can(f"{ITEM}.update")

    def can_order(self) -> bool:
        return self.perms.can(f"{ORDER}.create")

    # ---- catalogue ----------------------------------------------------------------------

    def items(
        self,
        *,
        category: str = "",
        include_inactive: bool = False,
        q: str = "",
        availability: str = "",
    ) -> list[ShopItem]:
        """``q``: every word in the name or the code."""
        stmt = self.items_repo.query()
        if not include_inactive:
            stmt = stmt.where(ShopItem.is_active.is_(True))
        if category:
            if category not in CATEGORIES:
                raise ValidationFailed({"category": "shop.error.category"})
            stmt = stmt.where(ShopItem.category == category)
        rows = self.items_repo.list(stmt.order_by(ShopItem.sort_order, ShopItem.name, ShopItem.id))
        if availability:  # of its sizes: what the card says
            rows = [i for i in rows if i.state == availability]
        if not q:
            return list(rows)
        terms = words(q)
        return [i for i in rows if terms and matches(terms, i.name, i.code)]

    def categories(self, *, include_inactive: bool = False) -> list[str]:
        """Categories that have something, in the catalogue's order."""
        stmt = select(ShopItem.category).where(
            ShopItem.club_id == self.ctx.club_id, ShopItem.deleted_at.is_(None)
        )
        if not include_inactive:
            stmt = stmt.where(ShopItem.is_active.is_(True))
        used = set(self.session.scalars(stmt.distinct()))
        return [c for c in CATEGORIES if c in used]

    def item(self, item_id: str) -> ShopItem:
        return self.items_repo.get(item_id)

    def by_code(self) -> dict[str, ShopItem]:
        """Live items that have a code, by the code."""
        stmt = self.items_repo.query().where(ShopItem.code.is_not(None))
        return {i.code: i for i in self.items_repo.list(stmt) if i.code}

    def code_taken(self, code: str, existing: ShopItem | None) -> bool:
        stmt = self.items_repo.query().where(ShopItem.code == code)
        if existing is not None:
            stmt = stmt.where(ShopItem.id != existing.id)
        return self.session.scalar(stmt.limit(1)) is not None

    def clean_item(self, raw: Mapping[str, Any], existing: ShopItem | None) -> dict[str, Any]:
        errors: dict[str, str] = {}

        def value(key: str, default: Any = None) -> Any:
            if key in raw and raw[key] is not None:
                return raw[key]
            return getattr(existing, key) if existing is not None else default

        code: str | None = None
        try:
            code = clean_code(value("code"))
        except ValueError:
            errors["code"] = "shop.error.code"
        if code is not None and self.code_taken(code, existing):
            errors["code"] = "shop.error.code_taken"
        name = " ".join(str(value("name") or "").split())
        if not name:
            errors["name"] = "shop.error.name"
        elif len(name) > NAME_MAX:
            errors["name"] = "shop.error.name_long"
        category = str(value("category", "other") or "other")
        if category not in CATEGORIES:
            errors["category"] = "shop.error.category"
        description = str(value("description") or "").replace("\r\n", "\n").strip()
        if len(description) > DESCRIPTION_MAX:
            errors["description"] = "shop.error.description_long"
        raw_price = value("price")  # typed text, a number from the API or the stored price
        price = None
        if raw_price not in (None, ""):
            price = parse_money(raw_price)
            if price is None or not 0 <= price <= PRICE_MAX:
                errors["price"] = "shop.error.price"
        currency = str(value("currency", "UAH") or "UAH")
        if currency not in CURRENCIES:
            errors["currency"] = "shop.error.currency"
        names: list[str] = []
        try:
            # Not sent: the sizes stay exactly as they are.
            sent = raw.get("sizes")
            kept = existing is not None and (sent is None or sent == existing.sizes)
            names = existing.size_list if existing and kept else clean_names(raw.get("sizes"))
        except ValueError:
            errors["sizes"] = "shop.error.sizes"
        else:
            if existing is not None and self.stock.holds_goods(existing, names):
                errors["sizes"] = "shop.error.size_has_stock"
        expected_on = None
        try:
            expected_on = clean_day(
                value("expected_on"),
                existing.expected_on if existing is not None else None,
                self.ctx.today(),
            )
        except ValueError:
            errors["expected_on"] = "shop.error.expected_on"
        availability = str(value("availability", "to_order") or "to_order")
        if availability not in AVAILABILITY:
            errors["availability"] = "shop.error.availability"
        try:
            sort_order = int(str(value("sort_order", 0) or 0))
        except ValueError:
            sort_order = -1
        if not 0 <= sort_order <= 9999:
            errors["sort_order"] = "shop.error.sort_order"
        if errors:
            raise ValidationFailed(errors)
        return {
            "code": code,
            "name": name,
            "category": category,
            "description": description or None,
            "price": price,
            "currency": currency,
            "sizes": names,
            "count_stock": _flag(value("count_stock", False)),
            "availability": availability,
            "expected_on": expected_on,
            "is_active": _flag(value("is_active", True)),
            "sort_order": sort_order,
        }

    def save_item(
        self,
        raw: Mapping[str, Any],
        existing: ShopItem | None = None,
        *,
        photo: bytes | None = None,
        remove_photo: bool = False,
        prepared: PreparedPhoto | None = None,
    ) -> ShopItem:
        """``photo`` is a file as uploaded; ``prepared`` is one that was checked and
        processed by the caller (the import), so it is not decoded a second time."""
        self.perms.require(f"{ITEM}.{'update' if existing else 'create'}")
        old_files: list[str | None] = []
        if photo is not None:
            prepared = PreparedPhoto(
                square_photo(photo, max_mb=self.max_upload_mb), hashlib.sha256(photo).hexdigest()
            )
        if existing is not None:
            # First the row, then what is written to it: the fields that are not sent keep
            # what they are now, not what they were when the item was read.
            self.stock.lock(existing.id)
        values = self.clean_item(raw, existing)
        names: list[str] = values.pop("sizes")
        discard: Callable[[], None] | None = None
        if prepared is not None:
            assert self.storage is not None
            full = new_key(self.ctx.club_id, "shop", "jpg")
            thumb = new_key(self.ctx.club_id, "shop", "jpg")
            if existing is not None:
                old_files = [existing.photo_key, existing.photo_thumb_key]
                for twin in existing.more_photos:  # it was among the others: not twice
                    if twin.photo_sha256 == prepared.sha256:
                        old_files += [twin.photo_key, twin.photo_thumb_key]
                        twin.deleted_at, twin.deleted_by = utcnow(), self.ctx.actor.user_id
            values["photo_key"], values["photo_thumb_key"] = full, thumb
            values["photo_sha256"] = prepared.sha256
            # The new files must not outlive a failure: not one here (the second file,
            # the row itself), not a later one in the same transaction (an import).
            discard = discard_on_rollback(self.session, self.storage, (full, thumb))
        elif remove_photo and existing is not None:
            old_files = [existing.photo_key, existing.photo_thumb_key]
            # The next one takes its place: the others are not left without a main one.
            heir = next(iter(existing.more_photos), None)
            for key in ("photo_key", "photo_thumb_key", "photo_sha256"):
                values[key] = getattr(heir, key) if heir is not None else None
            if heir is not None:
                heir.deleted_at, heir.deleted_by = utcnow(), self.ctx.actor.user_id
        try:
            if prepared is not None and self.storage is not None:
                self.storage.put(values["photo_key"], prepared.image.full)
                self.storage.put(values["photo_thumb_key"], prepared.image.thumb)
            if existing is None:
                item = self.items_repo.add(ShopItem(**values))
            else:
                item = self.items_repo.update(existing, values)
            self.session.flush()
            self.stock.set_names(item, names)
        except BaseException:
            if discard is not None:
                discard()
            raise
        if self.storage is not None:
            delete_after_commit(self.session, self.storage, old_files)
        self.session.expire(item, ["more_photos"])
        return item

    # ---- orders -------------------------------------------------------------------------

    def athletes(self) -> list[Athlete]:
        """Active athletes the viewer may order for."""
        stmt = (
            select(Athlete)
            .where(
                Athlete.club_id == self.ctx.club_id,
                Athlete.deleted_at.is_(None),
                Athlete.status == AthleteStatus.ACTIVE.value,
            )
            .order_by(Athlete.sort_name)
        )
        return list(self.session.scalars(scoped(stmt, self.ctx)))

    def _visible_orders(self) -> Any:
        stmt = self.orders_repo.query()
        if self.ctx.actor.is_admin:
            return stmt
        mine = scoped(
            select(Athlete.id).where(
                Athlete.club_id == self.ctx.club_id, Athlete.deleted_at.is_(None)
            ),
            self.ctx,
        )
        return stmt.where(
            or_(ShopOrder.created_by == self.ctx.actor.user_id, ShopOrder.athlete_id.in_(mine))
        )

    def _named(self) -> Any:
        """The athletes whose names the viewer reads in an order: an administrator also
        those in the recycle bin."""
        names = select(Athlete).where(Athlete.club_id == self.ctx.club_id)
        if self.ctx.actor.is_admin:
            return names
        return scoped(names.where(Athlete.deleted_at.is_(None)), self.ctx)

    def _rows(self, found: Sequence[ShopOrder]) -> list[OrderRow]:
        """Orders with the athlete's name (when the viewer may see the athlete; an
        administrator also sees one who is in the recycle bin) and whether the item's
        page can be opened."""
        ids = {o.athlete_id for o in found if o.athlete_id}
        people: dict[str, Athlete] = {}
        if ids:
            names = self._named().where(Athlete.id.in_(ids))
            people = {a.id: a for a in self.session.scalars(names)}
        item_ids = {o.item_id for o in found if o.item_id}
        open_items: set[str] = set()
        items: dict[str, ShopItem] = {}
        if item_ids:
            known = select(ShopItem).where(
                ShopItem.club_id == self.ctx.club_id, ShopItem.id.in_(item_ids)
            )
            items = {i.id: i for i in self.session.scalars(known)}
            manage = self.can_manage()
            open_items = {
                i.id for i in items.values() if i.deleted_at is None and (i.is_active or manage)
            }
        cabinets = self.cabinet_accounts({o.created_by for o in found if o.created_by})
        marks = MinorMarks(o for o in found if o.created_by in cabinets)
        return [
            OrderRow(
                o,
                people.get(o.athlete_id or ""),
                (o.item_id or "") in open_items,
                cabinets.get(o.created_by or ""),
                self._left(items.get(o.item_id or ""), o),
                marks,
            )
            for o in found
        ]

    def _left(self, item: ShopItem | None, order: ShopOrder) -> int | None:
        if item is None or not item.count_stock or order.status not in ("new", "ordered"):
            return None
        size = self.stock.of_order(item, order)
        return size.stock if size is not None else None

    def cabinet_accounts(self, user_ids: set[str]) -> dict[str, str]:
        """Which of these users are accounts of a personal cabinet in this club (an
        athlete or a parent), with the name the staff knows them by."""
        if not user_ids:
            return {}
        rows = self.session.execute(
            select(User.id, User.display_name, User.username)
            .join(UserClub, UserClub.user_id == User.id)
            .where(
                User.id.in_(user_ids),
                UserClub.club_id == self.ctx.club_id,
                UserClub.role == Role.ATHLETE.value,
            )
        )
        return {uid: name or username for uid, name, username in rows}

    def orders(self, *, status: str = "", limit: int = PAGE, offset: int = 0) -> list[OrderRow]:
        """Visible orders, the newest first. ``status``: one status, ``open`` (still to
        be handled) or empty for all."""
        stmt = self._visible_orders()
        if status == "open":
            stmt = stmt.where(ShopOrder.status.in_(OPEN))
        elif status:
            if status not in STATUSES:
                raise ValidationFailed({"status": "shop.error.status"})
            stmt = stmt.where(ShopOrder.status == status)
        stmt = stmt.order_by(ShopOrder.created_at.desc(), ShopOrder.id.desc())
        return self._rows(self.orders_repo.list(stmt.limit(limit).offset(offset)))

    def find_groups(
        self,
        *,
        q: str = "",
        paid: str = "",
        days: tuple[date | None, date | None] = (None, None),
    ) -> list[FoundGroup]:
        """What was ordered together, or alone, of the visible orders, the newest first.
        ``q``: every word in the names of the things, the customer or the athlete;
        ``paid``: yes (all of it) or no; ``days``: from and to, by the club's calendar."""
        stmt = self._visible_orders().with_only_columns(
            ShopOrder.id,
            ShopOrder.basket_id,
            ShopOrder.status,
            ShopOrder.paid,
            ShopOrder.created_at,
            ShopOrder.athlete_id,
            ShopOrder.customer,
            ShopOrder.item_name,
        )
        by_key: dict[str, list[Any]] = {}
        for r in self.session.execute(
            stmt.order_by(ShopOrder.created_at.desc(), ShopOrder.id.desc())
        ):
            by_key.setdefault(r.basket_id or r.id, []).append(r)
        found = people_and_things(self.session, self._named(), self.perms, q)
        first, last = days
        zone = club_timezone(self.session, self.ctx.club_id) if first or last else UTC

        def inside(at: Any) -> bool:
            day = (at if at.tzinfo else at.replace(tzinfo=UTC)).astimezone(zone).date()
            return (first is None or day >= first) and (last is None or day <= last)

        out = []
        for key, rows in by_key.items():
            if paid and is_paid(rows) != (paid == "yes"):
                continue
            if (first or last) and not inside(rows[0].created_at):
                continue
            things = [r.item_name for r in rows]
            if any(found(a, c, *things) for a, c in {(r.athlete_id, r.customer) for r in rows}):
                out.append(FoundGroup(key, frozenset(r.status for r in rows)))
        return out

    def groups(self, keys: Sequence[str]) -> list[OrderGroup]:
        """The visible orders with these keys of ``find_groups``, in the same order, each
        with everything ordered together with it, whatever its status."""
        by_key: dict[str, list[OrderRow]] = {}
        for i in range(0, len(keys), 500):
            part = keys[i : i + 500]
            stmt = self._visible_orders().where(
                or_(
                    ShopOrder.basket_id.in_(part),
                    ShopOrder.basket_id.is_(None) & ShopOrder.id.in_(part),
                )
            )
            for r in self._rows(self.orders_repo.list(stmt)):
                by_key.setdefault(r.order.basket_id or r.order.id, []).append(r)
        return [
            OrderGroup(sorted(by_key[k], key=lambda r: r.order.id)) for k in keys if k in by_key
        ]

    def counts(self) -> dict[str, int]:
        """Visible orders by status (also ``open`` and ``all``). Things ordered together
        count once in each status they have."""
        base = self._visible_orders().subquery()
        orders = func.count(func.distinct(func.coalesce(base.c.basket_id, base.c.id)))
        found = self.session.execute(select(base.c.status, orders).group_by(base.c.status))
        by: dict[str, int] = {status: number for status, number in found}
        out = {s: by.get(s, 0) for s in STATUSES}
        out["open"] = int(self.session.scalar(select(orders).where(base.c.status.in_(OPEN))) or 0)
        out["all"] = int(self.session.scalar(select(orders)) or 0)
        return out

    def order(self, order_id: str) -> ShopOrder:
        stmt = self._visible_orders().where(ShopOrder.id == order_id)
        found = next(iter(self.orders_repo.list(stmt)), None)
        if found is None:
            raise NotFound(f"ShopOrder {order_id}")
        return found

    def rows(self, orders: Sequence[ShopOrder]) -> list[OrderRow]:
        return self._rows(orders)

    def row(self, order: ShopOrder) -> OrderRow:
        return self._rows([order])[0]

    def basket(self) -> Basket:
        """The caller's own basket."""
        return Basket(self.session, self.ctx, QUANTITY_MAX, "shop.error.quantity")

    def visible_item(self, item_id: str) -> ShopItem:
        """An item for somebody looking at the catalogue: one taken off it is not found,
        except by those who manage the catalogue."""
        item = self.item(item_id)
        if not item.is_active and not self.can_manage():
            raise NotFound(f"ShopItem {item_id}")
        return item

    def create_order(self, item: ShopItem, raw: Mapping[str, Any]) -> ShopOrder:
        """One thing. The errors name the fields of its form."""
        size = " ".join(str(raw.get("size") or "").split())
        quantity = clean_quantity(raw.get("quantity"), QUANTITY_MAX)
        errors = problems(item, size, quantity, "shop.error.quantity")
        return self._make([Asked(item, size, quantity or 1)], raw, errors)[0]

    def place(self, asked: Sequence[Asked], raw: Mapping[str, Any]) -> list[ShopOrder]:
        """Several things in one order: all of them or none."""
        errors: dict[str, str] = {}
        if not 1 <= len(asked) <= LINES_MAX:
            errors["lines"] = "shop.error.basket_size"
        for n, a in enumerate(asked):
            quantity = clean_quantity(a.quantity, QUANTITY_MAX)
            found = problems(a.item, a.size, quantity, "shop.error.quantity")
            if found:
                errors[f"lines.{n}"] = next(iter(found.values()))
        return self._make(asked, raw, errors)

    def _make(
        self, asked: Sequence[Asked], raw: Mapping[str, Any], errors: dict[str, str]
    ) -> list[ShopOrder]:
        """``raw``: ``athlete_id`` or ``customer``, ``note``; ``issued``: the things are
        handed over at once; ``paid``, ``paid_on``, ``paid_method``."""
        self.perms.require(f"{ORDER}.create")
        athlete_id = str(raw.get("athlete_id") or "") or None
        customer = " ".join(str(raw.get("customer") or "").split())
        if athlete_id and athlete_id not in {a.id for a in self.athletes()}:
            errors["athlete_id"] = "shop.error.athlete"
        if not athlete_id and not customer:
            errors["athlete_id"] = "shop.error.who"
        if len(customer) > NAME_MAX:
            errors["customer"] = "shop.error.customer_long"
        note = str(raw.get("note") or "").strip()
        if len(note) > NOTE_MAX:
            errors["note"] = "shop.error.note_long"
        if errors:
            raise ValidationFailed(errors)
        basket_id = new_id() if len(asked) > 1 else None
        orders = [
            self.orders_repo.add(
                order_row(
                    a,
                    athlete_id=athlete_id,
                    customer=customer or None,
                    note=note or None,
                    basket_id=basket_id,
                )
            )
            for a in asked
        ]
        self.session.flush()
        bus.publish(
            self.session,
            OrderRequested(
                club_id=self.ctx.club_id,
                actor_id=self.ctx.actor.user_id,
                order_id=orders[0].id,
                item_id=orders[0].item_id,
                athlete_id=athlete_id,
            ),
        )
        now = {k: raw[k] for k in ("paid", "paid_on", "paid_method") if raw.get(k)}
        if _flag(raw.get("issued")):
            now["status"] = "issued"
        if now:
            self.update_together(orders[0], now)
        return orders

    def lock_order(self, order: ShopOrder) -> ShopOrder:
        """The order as it is now; whoever else changes it waits for this transaction."""
        begin_write(self.session)
        return cast(ShopOrder, self.session.scalars(order_lock(order.id)).one())

    def update_order(self, order: ShopOrder, raw: Mapping[str, Any]) -> ShopOrder:
        """Move one thing along, mark it paid, change the note. ``was``: ``seen_as`` of
        the order the person saw; when somebody (or the family) changed since what is to be
        written over, nothing is written."""
        self.perms.require(f"{ORDER}.update")
        order = self.lock_order(order)
        if _changed_since(order, raw):
            raise ValidationFailed({"status": "shop.error.order_changed"})
        values: dict[str, Any] = {}
        if raw.get("status") is not None:
            status = str(raw["status"])
            if status not in STATUSES:
                raise ValidationFailed({"status": "shop.error.status"})
            values["status"] = status
        values |= clean_payment(raw, order, self.ctx.today())
        if raw.get("price") is not None:  # agreed since; "": not known (yet)
            blank = str(raw["price"]).strip() == ""
            price = None if blank else parse_money(raw["price"])
            if not blank and (price is None or not 0 <= price <= PRICE_MAX):
                raise ValidationFailed({"price": "shop.error.price"})
            values["price"] = price
        if raw.get("note") is not None:
            note = str(raw["note"]).strip()
            if len(note) > NOTE_MAX:
                raise ValidationFailed({"note": "shop.error.note_long"})
            if (note or None) != order.note:
                # The note of a request made from a cabinet is that account's own text
                # and is shown to it: the staff does not write there.
                if order.created_by and self.cabinet_accounts({order.created_by}):
                    raise ValidationFailed({"note": "shop.error.note_from_cabinet"})
                values["note"] = note or None
        ready = values.get("status") == "ready" != order.status
        if "status" in values:
            self.stock.move_with(order, values["status"])
        if values:
            self.orders_repo.update(order, values)
            self.session.flush()
        if ready:
            self._tell_ready([order])
        return order

    def together(self, order: ShopOrder) -> list[ShopOrder]:
        """Everything the viewer sees of what was ordered with ``order``, itself too."""
        if order.basket_id is None:
            return [order]
        stmt = self._visible_orders().where(ShopOrder.basket_id == order.basket_id)
        return list(self.orders_repo.list(stmt.order_by(ShopOrder.id)))

    def update_together(self, order: ShopOrder, raw: Mapping[str, Any]) -> list[ShopOrder]:
        """One step for the whole order: all of it or nothing.

        ``status``: "ordered" is said of what is new; "ready" of what is not put aside
        yet; "issued" of what is ready, or, when nothing is, of all that is not issued
        yet; "cancelled" of everything not issued. The payment goes to what is not
        cancelled and not paid yet (or to all of it, when all of it is paid: a correction).
        ``was``: ``seen_as`` of the page the person looked at."""
        self.perms.require(f"{ORDER}.update")
        rows = [self.lock_order(o) for o in self.together(order)]
        if raw.get("was") not in (None, "", seen_as(rows)):
            raise ValidationFailed({"status": "shop.error.order_changed"})
        status = raw.get("status")
        if status is not None:
            waiting = [o for o in rows if o.status in OPEN]
            if status == "ordered":
                moved = [o for o in rows if o.status == "new"]
            elif status == "ready":
                moved = [o for o in rows if o.status in ("new", "ordered")]
            elif status == "issued":
                moved = [o for o in rows if o.status == "ready"] or waiting
            elif status == "cancelled":
                moved = waiting
            else:
                raise ValidationFailed({"status": "shop.error.status"})
            # The numbers are locked item by item: always in the same order, so that two
            # orders for the same things never wait for each other.
            for o in sorted(moved, key=lambda o: (o.item_id or "", o.id)):
                try:
                    self.stock.move_with(o, status)
                except ValidationFailed as exc:
                    short = exc.errors.get("status") == "shop.error.stock_short"
                    if short and len(rows) > 1:
                        raise ValidationFailed({"status": "shop.error.stock_short_one"}) from exc
                    raise
                self.orders_repo.update(o, {"status": status})
            self.session.flush()
            if status == "ready":
                self._tell_ready(moved)
        if any(raw.get(k) is not None for k in ("paid", "paid_on", "paid_method")):
            live = [o for o in rows if o.status != "cancelled"]
            due = [o for o in live if not o.paid]
            whole = raw.get("paid") is not None and not _flag(raw["paid"])
            for o in live if whole or not due else due:
                self.orders_repo.update(o, clean_payment(raw, o, self.ctx.today()))
        self.session.flush()
        return rows

    def _tell_ready(self, orders: Sequence[ShopOrder]) -> None:
        """The family hears that it can come for these things."""
        athlete_id = orders[0].athlete_id if orders else None
        if athlete_id is None:
            return
        bus.publish(
            self.session,
            OrdersReady(
                club_id=self.ctx.club_id,
                actor_id=self.ctx.actor.user_id,
                order_ids=tuple(o.id for o in orders),
                athlete_id=athlete_id,
            ),
        )


def shop_service(session: Session, ctx: ClubContext) -> ShopService:
    return ShopService(session, ctx, PermissionService(session, ctx.actor))


def new_orders(session: Session, ctx: ClubContext) -> int:
    """Home page: order requests nobody has taken up yet (for those who can open them:
    the orders page belongs to the catalogue)."""
    svc = shop_service(session, ctx)
    return svc.counts()["new"] if svc.perms.can(f"{ITEM}.read") else 0
