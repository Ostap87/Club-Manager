"""The catalogue in the personal cabinet: what is on offer, order requests for one's own
athletes, the account's own requests.

Who may do what is decided by ownership, not by the permission levels of the staff: the
account sees the active catalogue, asks for an item for an athlete it owns today
(``PortalService.mine``), sees the requests it filed for those athletes and may cancel
one that is still new. Nothing else can be changed from the cabinet: no prices, no
statuses, no payments.

It also reads what the club recorded for its athletes, and a parent reads what the child's
own account asked for; only its own requests can be cancelled.

The limits count what the account can see: the requests it filed for the athletes it
owns today. A request for an athlete it no longer owns is the club's to finish and does
not hold the account back. Things asked for together count as one request.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from datetime import date, timedelta
from typing import Any

from sqlalchemy import and_, func, or_, select, update
from sqlalchemy.orm import Session

from app.core.audit.service import record
from app.core.context import ClubContext
from app.core.db import lately, utcnow
from app.core.errors import ValidationFailed
from app.core.events.bus import bus
from app.core.ids import new_id
from app.core.models import Role, UserClub
from app.core.search import matches, words
from app.core.tenancy import NotFound, TenantRepository
from app.modules.athletes.models import Athlete
from app.modules.portal.minors import own_minor, parents_pay
from app.modules.portal.models import PortalLink
from app.modules.portal.service import Mine, PortalService
from app.modules.shop.basket import LINES_MAX, Asked, Basket, clean_quantity, order_row, problems
from app.modules.shop.events import OrderRequested
from app.modules.shop.models import ShopItem, ShopOrder
from app.modules.shop.service import CATEGORIES, NOTE_MAX, OPEN, can_be_ordered_for
from app.modules.shop.stock import row_named

QUANTITY_MAX = 5
OPEN_MAX = 10  # open requests per account
# Requests an account may file in 24 hours, cancelled ones included: filing and
# cancelling in a loop would otherwise fill the staff's list and the audit log.
DAILY_MAX = 20
ORDERS_SHOWN = 100


class _ItemRepo(TenantRepository[ShopItem]):
    model = ShopItem


class _OrderRepo(TenantRepository[ShopOrder]):
    model = ShopOrder


class CabinetShop:
    def __init__(self, session: Session, ctx: ClubContext, today: date | None = None) -> None:
        self.session = session
        self.ctx = ctx
        self.today = today or ctx.today()
        self.items_repo = _ItemRepo(session, ctx)
        self.orders_repo = _OrderRepo(session, ctx)
        self.portal = PortalService(session, ctx)

    # ---- who ----------------------------------------------------------------------------

    def mine(self) -> list[Mine]:
        return self.portal.mine(self.today)

    def athlete(self, athlete_id: str) -> Athlete:
        """One of the account's athletes today; NotFound for any other."""
        return self.portal.my_athlete(athlete_id, self.today).athlete

    def parents_pay(self) -> set[str]:
        """The athletes whose payments this account is not shown: the parents see them."""
        return {m.athlete.id for m in self.mine() if parents_pay(self.session, m, self.today)}

    def for_whom(self) -> list[Mine]:
        """The account's athletes a request can be made for: the staff's own rule (an
        athlete who trains now, not one who paused or left)."""
        return [m for m in self.mine() if can_be_ordered_for(m.athlete)]

    # ---- the catalogue ------------------------------------------------------------------

    def items(self, category: str = "", *, q: str = "", availability: str = "") -> list[ShopItem]:
        stmt = self.items_repo.query().where(ShopItem.is_active.is_(True))
        if category in CATEGORIES:
            stmt = stmt.where(ShopItem.category == category)
        rows = self.items_repo.list(stmt.order_by(ShopItem.sort_order, ShopItem.name, ShopItem.id))
        if availability:  # of its sizes: what the card says
            rows = [i for i in rows if i.state == availability]
        if not q:
            return list(rows)
        terms = words(q)
        return [i for i in rows if terms and matches(terms, i.name, i.code)]

    def categories(self) -> list[str]:
        used = set(
            self.session.scalars(
                select(ShopItem.category)
                .where(
                    ShopItem.club_id == self.ctx.club_id,
                    ShopItem.deleted_at.is_(None),
                    ShopItem.is_active.is_(True),
                )
                .distinct()
            )
        )
        return [c for c in CATEGORIES if c in used]

    def item(self, item_id: str) -> ShopItem:
        """An item on offer; one taken off the catalogue is not found."""
        item = self.items_repo.get(item_id)
        if not item.is_active:
            raise NotFound(f"ShopItem {item_id}")
        return item

    # ---- the account's requests ---------------------------------------------------------

    def _own(self) -> Any:
        """The requests this account filed for the athletes it owns today."""
        ids = [m.athlete.id for m in self.mine()]
        return self.orders_repo.query().where(
            ShopOrder.created_by == self.ctx.actor.user_id, ShopOrder.athlete_id.in_(ids)
        )

    def _shown(self) -> Any:
        """What the account reads: its own requests and, as a parent or an adult athlete,
        what the staff recorded for its athletes and what the athlete's own account asked
        for. The requests of another parent stay that parent's."""
        me = self.ctx.actor.user_id
        mine = self.mine()
        ids = [m.athlete.id for m in mine]
        elder = [m.athlete.id for m in mine if not own_minor(m, self.today)]
        staff = select(UserClub.user_id).where(
            UserClub.club_id == self.ctx.club_id, UserClub.role != Role.ATHLETE.value
        )
        child = select(PortalLink.user_id).where(
            PortalLink.club_id == self.ctx.club_id,
            PortalLink.athlete_id == ShopOrder.athlete_id,
            PortalLink.relation == "self",
        )
        return self.orders_repo.query().where(
            ShopOrder.athlete_id.in_(ids),
            or_(
                ShopOrder.created_by == me,
                and_(
                    ShopOrder.athlete_id.in_(elder),
                    or_(
                        ShopOrder.created_by.is_(None),
                        ShopOrder.created_by.in_(staff),
                        ShopOrder.created_by.in_(child),
                    ),
                ),
            ),
        )

    def is_own(self, order: ShopOrder) -> bool:
        return order.created_by == self.ctx.actor.user_id

    def orders(self) -> list[ShopOrder]:
        stmt = self._shown().order_by(ShopOrder.created_at.desc(), ShopOrder.id.desc())
        return list(self.orders_repo.list(stmt.limit(ORDERS_SHOWN)))

    def of_athlete(self, athlete: Athlete) -> list[ShopOrder]:
        """What the account reads of the orders for one of its athletes, the newest first."""
        stmt = self._shown().where(ShopOrder.athlete_id == athlete.id)
        return list(
            self.session.scalars(stmt.order_by(ShopOrder.created_at.desc(), ShopOrder.id.desc()))
        )

    def groups(self) -> list[list[ShopOrder]]:
        """The same, with what was asked for together side by side."""
        by_key: dict[str, list[ShopOrder]] = {}
        rows = self.orders()
        last = rows[-1].basket_id if len(rows) == ORDERS_SHOWN else None
        if last:  # the oldest basket may be cut by the limit: whole or not at all
            whole = self.session.scalar(
                select(func.count()).select_from(
                    self._shown().where(ShopOrder.basket_id == last).subquery()
                )
            )
            if whole != sum(o.basket_id == last for o in rows):
                rows = [o for o in rows if o.basket_id != last]
        for o in rows:
            by_key.setdefault(o.basket_id or o.id, []).append(o)
        return [sorted(rows, key=lambda o: o.id) for rows in by_key.values()]

    def order(self, order_id: str) -> ShopOrder:
        found = self.session.scalar(self._own().where(ShopOrder.id == order_id))
        if found is None:
            raise NotFound(f"ShopOrder {order_id}")
        return found

    def open_count(self) -> int:
        """Open requests the account can see (and cancel while they are new)."""
        own = self._own().where(ShopOrder.status.in_(OPEN)).subquery()
        together = func.count(func.distinct(func.coalesce(own.c.basket_id, own.c.id)))
        return int(self.session.scalar(select(together)) or 0)

    def filed_lately(self) -> int:
        """Requests the account filed in the last 24 hours, whatever became of them."""
        together = func.count(func.distinct(func.coalesce(ShopOrder.basket_id, ShopOrder.id)))
        stmt = select(together).where(
            ShopOrder.club_id == self.ctx.club_id,
            ShopOrder.created_by == self.ctx.actor.user_id,
            lately(ShopOrder.created_at, timedelta(days=1), utcnow()),
        )
        return int(self.session.scalar(stmt) or 0)

    def request(self, item: ShopItem, raw: Mapping[str, Any]) -> ShopOrder:
        """A request to order ``item`` for one of the account's athletes. It becomes an
        ordinary order with the status "new", the item's name and price copied."""
        size = " ".join(str(raw.get("size") or "").split())
        quantity = clean_quantity(raw.get("quantity"), QUANTITY_MAX)
        errors = problems(item, size, quantity, "shop.cabinet.error.quantity")
        return self._make([Asked(item, size, quantity or 1)], raw, errors, "item_id")[0]

    def place(self, asked: Sequence[Asked], raw: Mapping[str, Any]) -> list[ShopOrder]:
        """Several things in one request: all of them or none."""
        errors: dict[str, str] = {}
        if not 1 <= len(asked) <= LINES_MAX:
            errors["lines"] = "shop.error.basket_size"
        for n, a in enumerate(asked):
            quantity = clean_quantity(a.quantity, QUANTITY_MAX)
            found = problems(a.item, a.size, quantity, "shop.cabinet.error.quantity")
            if not found and any(b.item is a.item and b.size == a.size for b in asked[:n]):
                found = {"item_id": "shop.cabinet.error.twice"}  # else no limit of pieces
            if found:
                errors[f"lines.{n}"] = next(iter(found.values()))
        return self._make(asked, raw, errors, "basket")

    def _make(
        self,
        asked: Sequence[Asked],
        raw: Mapping[str, Any],
        errors: dict[str, str],
        field: str,
    ) -> list[ShopOrder]:
        """``field``: where the limits are told."""
        mine = self.for_whom()
        athlete_id = str(raw.get("athlete_id") or "")
        if not athlete_id and len(mine) == 1:
            athlete_id = mine[0].athlete.id
        if athlete_id not in {m.athlete.id for m in mine}:
            errors["athlete_id"] = "shop.error.athlete"
        note = str(raw.get("note") or "").strip()
        if len(note) > NOTE_MAX:
            errors["note"] = "shop.error.note_long"
        if not errors:
            if self.open_count() >= OPEN_MAX:
                errors[field] = "shop.cabinet.error.too_many"
            elif self.filed_lately() >= DAILY_MAX:
                errors[field] = "shop.cabinet.error.daily"
            elif any(self._asked_already(a, athlete_id) for a in asked):
                errors[field] = (
                    "shop.cabinet.error.duplicate"
                    if len(asked) == 1
                    else "shop.cabinet.error.duplicate_one"
                )
        if errors:
            raise ValidationFailed(errors)
        basket_id = new_id() if len(asked) > 1 else None
        orders = [
            self.orders_repo.add(
                order_row(a, athlete_id=athlete_id, note=note or None, basket_id=basket_id)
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
        return orders

    def _asked_already(self, asked: Asked, athlete_id: str) -> bool:
        return (
            self.session.scalar(
                self._own()
                .where(
                    ShopOrder.item_id == asked.item.id,
                    ShopOrder.athlete_id == athlete_id,
                    # Its name may be another one by now.
                    or_(
                        ShopOrder.size_id == getattr(row_named(asked.item, asked.size), "id", ""),
                        ShopOrder.size == asked.size if asked.size else ShopOrder.size.is_(None),
                    ),
                    ShopOrder.status == "new",
                )
                .limit(1)
            )
            is not None
        )

    def basket(self) -> Basket:
        return Basket(self.session, self.ctx, QUANTITY_MAX, "shop.cabinet.error.quantity")

    def cancel_together(self, order: ShopOrder) -> None:
        """What is still new and not paid of everything the account asked for with
        ``order``."""
        stmt = self._own().where(
            ShopOrder.basket_id == order.basket_id,
            ShopOrder.status == "new",
            ShopOrder.paid.is_(False),
        )
        # In the order in which the staff locks them: nobody waits for the other.
        stmt = stmt.order_by(ShopOrder.id)
        rows = list(self.session.scalars(stmt)) if order.basket_id else [order]
        for row in rows or [order]:  # nothing left to cancel: ``cancel`` says why
            self.cancel(row)

    def cancel(self, order: ShopOrder) -> ShopOrder:
        """The account withdraws its own request while nobody has acted on it yet: a paid
        one is the club's to cancel, there is money to give back. The refusal does not say
        that it is paid: a minor whose parents pay is not told.

        One conditional UPDATE, not "read, compare, write": when the staff takes the
        request up at the same moment, the row no longer says "new" and nothing is
        written over the staff's change. A bulk UPDATE goes past the audit hook, so the
        entry is written here."""
        done = self.session.execute(
            update(ShopOrder)
            .where(
                ShopOrder.id == order.id,
                ShopOrder.club_id == self.ctx.club_id,
                ShopOrder.deleted_at.is_(None),
                ShopOrder.status == "new",
                ShopOrder.paid.is_(False),
            )
            .values(status="cancelled", updated_at=utcnow(), updated_by=self.ctx.actor.user_id)
            .execution_options(synchronize_session=False)
        )
        changed = int(getattr(done, "rowcount", 0))
        self.session.refresh(order)
        if changed != 1:
            why = "no_cancel" if order.status == "new" else "not_new"
            raise ValidationFailed({"status": f"shop.cabinet.error.{why}"})
        record(
            self.session,
            "update",
            ShopOrder.__tablename__,
            order.id,
            changes={"status": ["new", "cancelled"]},
        )
        return order
