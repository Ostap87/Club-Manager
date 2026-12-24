"""The catalogue and the order requests: validation, who sees which orders, statuses.

Catalogue: everybody with ``shop.item`` read sees the items on offer; the write level
manages them. Nothing is deleted: an item is taken off the catalogue.

Orders: an administrator sees all of them; a coach sees the orders they recorded and
those of the athletes in their member clubs. ``shop.order`` write records an order and
moves it along: new -> ordered -> ready -> issued (or cancelled); what that does to the
number left is in ``stock.py``.
"""

from __future__ import annotations

import hashlib
import re
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from decimal import Decimal
from typing import Any, cast

from sqlalchemy import Select, func, or_, select
from sqlalchemy.orm import Session

from app.core.context import ClubContext
from app.core.db import after_commit, after_rollback, begin_write
from app.core.errors import ValidationFailed
from app.core.events.bus import bus
from app.core.models import Role, User, UserClub
from app.core.money import CURRENCIES, parse_money
from app.core.rbac.service import PermissionService
from app.core.storage import Storage, delete_after_commit, new_key
from app.core.storage.images import ProcessedImage, square_photo
from app.core.tenancy import NotFound, TenantRepository
from app.modules.athletes.models import Athlete, AthleteStatus
from app.modules.athletes.queries import scoped
from app.modules.portal.minors import sent_by_minor
from app.modules.shop.events import OrderRequested
from app.modules.shop.models import OUT, ShopItem, ShopOrder
from app.modules.shop.stock import (
    AVAILABILITY,
    StockBook,
    choice_errors,
    clean_day,
    clean_names,
    row_named,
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
PAGE = 300  # orders shown on the page and returned by the API at once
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

    @property
    def by_minor(self) -> bool:
        """Asked by the athlete's own account while under 18 (``portal.minors``)."""
        return bool(self.from_cabinet) and sent_by_minor(self.order)


def _flag(value: Any) -> bool:
    if isinstance(value, str):
        return value.lower() in ("1", "true", "on", "yes")
    return bool(value)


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

    def items(self, *, category: str = "", include_inactive: bool = False) -> list[ShopItem]:
        stmt = self.items_repo.query()
        if not include_inactive:
            stmt = stmt.where(ShopItem.is_active.is_(True))
        if category:
            if category not in CATEGORIES:
                raise ValidationFailed({"category": "shop.error.category"})
            stmt = stmt.where(ShopItem.category == category)
        return list(
            self.items_repo.list(stmt.order_by(ShopItem.sort_order, ShopItem.name, ShopItem.id))
        )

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
            values["photo_key"], values["photo_thumb_key"] = full, thumb
            values["photo_sha256"] = prepared.sha256
            # The new files must not outlive a failure: not one here (the second file,
            # the row itself), not a later one in the same transaction (an import).
            discard = discard_on_rollback(self.session, self.storage, (full, thumb))
        elif remove_photo and existing is not None:
            old_files = [existing.photo_key, existing.photo_thumb_key]
            values["photo_key"] = values["photo_thumb_key"] = values["photo_sha256"] = None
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

    def _rows(self, found: Sequence[ShopOrder]) -> list[OrderRow]:
        """Orders with the athlete's name (when the viewer may see the athlete; an
        administrator also sees one who is in the recycle bin) and whether the item's
        page can be opened."""
        ids = {o.athlete_id for o in found if o.athlete_id}
        people: dict[str, Athlete] = {}
        if ids:
            names = select(Athlete).where(Athlete.club_id == self.ctx.club_id, Athlete.id.in_(ids))
            if not self.ctx.actor.is_admin:
                names = scoped(names.where(Athlete.deleted_at.is_(None)), self.ctx)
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
        return [
            OrderRow(
                o,
                people.get(o.athlete_id or ""),
                (o.item_id or "") in open_items,
                cabinets.get(o.created_by or ""),
                self._left(items.get(o.item_id or ""), o),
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

    def counts(self) -> dict[str, int]:
        """Visible orders by status (also ``open`` and ``all``)."""
        base = self._visible_orders().subquery()
        rows = self.session.execute(
            select(base.c.status, func.count()).group_by(base.c.status)
        ).all()
        by = {status: n for status, n in rows}
        out = {s: by.get(s, 0) for s in STATUSES}
        out["open"] = sum(out[s] for s in OPEN)
        out["all"] = sum(by.values())
        return out

    def order(self, order_id: str) -> ShopOrder:
        stmt = self._visible_orders().where(ShopOrder.id == order_id)
        found = next(iter(self.orders_repo.list(stmt)), None)
        if found is None:
            raise NotFound(f"ShopOrder {order_id}")
        return found

    def row(self, order: ShopOrder) -> OrderRow:
        return self._rows([order])[0]

    def visible_item(self, item_id: str) -> ShopItem:
        """An item for somebody looking at the catalogue: one taken off it is not found,
        except by those who manage the catalogue."""
        item = self.item(item_id)
        if not item.is_active and not self.can_manage():
            raise NotFound(f"ShopItem {item_id}")
        return item

    def create_order(self, item: ShopItem, raw: Mapping[str, Any]) -> ShopOrder:
        self.perms.require(f"{ORDER}.create")
        errors: dict[str, str] = {}
        if not item.is_active or item.state == OUT:
            errors["item_id"] = "shop.error.unavailable"
        athlete_id = str(raw.get("athlete_id") or "") or None
        customer = " ".join(str(raw.get("customer") or "").split())
        if athlete_id and athlete_id not in {a.id for a in self.athletes()}:
            errors["athlete_id"] = "shop.error.athlete"
        if not athlete_id and not customer:
            errors["athlete_id"] = "shop.error.who"
        if len(customer) > NAME_MAX:
            errors["customer"] = "shop.error.customer_long"
        size = " ".join(str(raw.get("size") or "").split())
        asked = raw.get("quantity")
        try:
            quantity = 1 if asked in (None, "") else int(str(asked))
        except ValueError:
            quantity = 0
        if not 1 <= quantity <= QUANTITY_MAX:
            errors["quantity"] = "shop.error.quantity"
        if "item_id" not in errors:
            errors = {**choice_errors(item, size, quantity), **errors}
        note = str(raw.get("note") or "").strip()
        if len(note) > NOTE_MAX:
            errors["note"] = "shop.error.note_long"
        if errors:
            raise ValidationFailed(errors)
        order = self.orders_repo.add(
            ShopOrder(
                item_id=item.id,
                item_name=item.name,
                athlete_id=athlete_id,
                customer=customer or None,
                size=size or None,
                size_id=getattr(row_named(item, size), "id", None),
                quantity=quantity,
                price=item.price,
                currency=item.currency,
                note=note or None,
            )
        )
        self.session.flush()
        bus.publish(
            self.session,
            OrderRequested(
                club_id=self.ctx.club_id,
                actor_id=self.ctx.actor.user_id,
                order_id=order.id,
                item_id=item.id,
                athlete_id=athlete_id,
            ),
        )
        return order

    def lock_order(self, order: ShopOrder) -> ShopOrder:
        """The order as it is now; whoever else changes it waits for this transaction."""
        begin_write(self.session)
        return cast(ShopOrder, self.session.scalars(order_lock(order.id)).one())

    def update_order(self, order: ShopOrder, raw: Mapping[str, Any]) -> ShopOrder:
        """Move the order along, mark it paid, change the note. ``was``: the status the
        person saw; when somebody (or the family) changed it since, nothing is written."""
        self.perms.require(f"{ORDER}.update")
        order = self.lock_order(order)
        if raw.get("was") not in (None, "", order.status):
            raise ValidationFailed({"status": "shop.error.order_changed"})
        values: dict[str, Any] = {}
        if raw.get("status") is not None:
            status = str(raw["status"])
            if status not in STATUSES:
                raise ValidationFailed({"status": "shop.error.status"})
            values["status"] = status
        if raw.get("paid") is not None:
            values["paid"] = _flag(raw["paid"])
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
        if "status" in values:
            self.stock.move_with(order, values["status"])
        return self.orders_repo.update(order, values) if values else order


def shop_service(session: Session, ctx: ClubContext) -> ShopService:
    return ShopService(session, ctx, PermissionService(session, ctx.actor))


def new_orders(session: Session, ctx: ClubContext) -> int:
    """Home page: order requests nobody has taken up yet (for those who can open them:
    the orders page belongs to the catalogue)."""
    svc = shop_service(session, ctx)
    return svc.counts()["new"] if svc.perms.can(f"{ITEM}.read") else 0
