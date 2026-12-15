"""The catalogue in the personal cabinet: what is on offer, order requests for one's own
athletes, the account's own requests.

Who may do what is decided by ownership, not by the permission levels of the staff: the
account sees the active catalogue, asks for an item for an athlete it owns today
(``PortalService.mine``), sees the requests it filed for those athletes and may cancel
one that is still new. Nothing else can be changed from the cabinet: no prices, no
statuses, no payments.

The limits count what the account can see: the requests it filed for the athletes it
owns today. A request for an athlete it no longer owns is the club's to finish and does
not hold the account back.
"""

from __future__ import annotations

from collections.abc import Mapping
from datetime import date, timedelta
from typing import Any

from sqlalchemy import func, select, update
from sqlalchemy.orm import Session

from app.core.audit.service import record
from app.core.context import ClubContext
from app.core.db import utcnow
from app.core.errors import ValidationFailed
from app.core.events.bus import bus
from app.core.models import Role
from app.core.modules.registry import ModuleAccess
from app.core.tenancy import NotFound, TenantRepository
from app.modules.athletes.models import Athlete
from app.modules.portal.service import Mine, PortalService
from app.modules.shop.events import OrderRequested
from app.modules.shop.models import ShopItem, ShopOrder
from app.modules.shop.service import CATEGORIES, NOTE_MAX, OPEN, can_be_ordered_for

PORTAL = "portal"
QUANTITY_MAX = 5
OPEN_MAX = 10  # open requests per account
# Requests an account may file in 24 hours, cancelled ones included: filing and
# cancelling in a loop would otherwise fill the staff's list and the audit log.
DAILY_MAX = 20
ORDERS_SHOWN = 100


def cabinets_on(session: Session, club_id: str) -> bool:
    """The personal cabinets are open (the cabinet's shop lives inside them). The shop
    depends on the portal module, so it is always installed here; this asks only whether
    the club keeps it switched on for the role. (A helper of the portal's own would be
    the place for it; ``messages`` and ``lessons`` carry the same few lines.)"""
    return ModuleAccess(session, club_id).is_enabled(PORTAL, Role.ATHLETE)


class _ItemRepo(TenantRepository[ShopItem]):
    model = ShopItem


class _OrderRepo(TenantRepository[ShopOrder]):
    model = ShopOrder


class CabinetShop:
    def __init__(self, session: Session, ctx: ClubContext, today: date | None = None) -> None:
        self.session = session
        self.ctx = ctx
        self.today = today or date.today()
        self.items_repo = _ItemRepo(session, ctx)
        self.orders_repo = _OrderRepo(session, ctx)
        self.portal = PortalService(session, ctx)

    # ---- who ----------------------------------------------------------------------------

    def mine(self) -> list[Mine]:
        return self.portal.mine(self.today)

    def athlete(self, athlete_id: str) -> Athlete:
        """One of the account's athletes today; NotFound for any other."""
        return self.portal.my_athlete(athlete_id, self.today).athlete

    def for_whom(self) -> list[Mine]:
        """The account's athletes a request can be made for: the staff's own rule (an
        athlete who trains now, not one who paused or left)."""
        return [m for m in self.mine() if can_be_ordered_for(m.athlete)]

    # ---- the catalogue ------------------------------------------------------------------

    def items(self, category: str = "") -> list[ShopItem]:
        stmt = self.items_repo.query().where(ShopItem.is_active.is_(True))
        if category in CATEGORIES:
            stmt = stmt.where(ShopItem.category == category)
        return list(self.items_repo.list(stmt.order_by(ShopItem.sort_order, ShopItem.name)))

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

    def orders(self) -> list[ShopOrder]:
        stmt = self._own().order_by(ShopOrder.created_at.desc()).limit(ORDERS_SHOWN)
        return list(self.orders_repo.list(stmt))

    def order(self, order_id: str) -> ShopOrder:
        found = self.session.scalar(self._own().where(ShopOrder.id == order_id))
        if found is None:
            raise NotFound(f"ShopOrder {order_id}")
        return found

    def open_count(self) -> int:
        """Open requests the account can see (and cancel while they are new)."""
        own = self._own().where(ShopOrder.status.in_(OPEN)).subquery()
        return int(self.session.scalar(select(func.count()).select_from(own)) or 0)

    def filed_lately(self) -> int:
        """Requests the account filed in the last 24 hours, whatever became of them."""
        stmt = select(func.count(ShopOrder.id)).where(
            ShopOrder.club_id == self.ctx.club_id,
            ShopOrder.created_by == self.ctx.actor.user_id,
            ShopOrder.created_at >= utcnow() - timedelta(days=1),
        )
        return int(self.session.scalar(stmt) or 0)

    def request(self, item: ShopItem, raw: Mapping[str, Any]) -> ShopOrder:
        """A request to order ``item`` for one of the account's athletes. It becomes an
        ordinary order with the status "new", the item's name and price copied."""
        errors: dict[str, str] = {}
        mine = self.for_whom()
        athlete_id = str(raw.get("athlete_id") or "")
        if not athlete_id and len(mine) == 1:
            athlete_id = mine[0].athlete.id
        if athlete_id not in {m.athlete.id for m in mine}:
            errors["athlete_id"] = "shop.error.athlete"
        if not item.is_active or item.availability == "out":
            errors["item_id"] = "shop.error.unavailable"
        size = " ".join(str(raw.get("size") or "").split())
        options = item.size_list
        if options and size not in options:
            errors["size"] = "shop.error.size"
        elif not options and size:
            errors["size"] = "shop.error.no_sizes"
        asked = raw.get("quantity")
        try:
            quantity = 1 if asked in (None, "") else int(str(asked))
        except ValueError:
            quantity = 0
        if not 1 <= quantity <= QUANTITY_MAX:
            errors["quantity"] = "shop.cabinet.error.quantity"
        note = str(raw.get("note") or "").strip()
        if len(note) > NOTE_MAX:
            errors["note"] = "shop.error.note_long"
        if not errors:
            if self.open_count() >= OPEN_MAX:
                errors["item_id"] = "shop.cabinet.error.too_many"
            elif self.filed_lately() >= DAILY_MAX:
                errors["item_id"] = "shop.cabinet.error.daily"
            elif self.session.scalar(
                self._own().where(
                    ShopOrder.item_id == item.id,
                    ShopOrder.athlete_id == athlete_id,
                    ShopOrder.size == size if size else ShopOrder.size.is_(None),
                    ShopOrder.status == "new",
                )
            ):
                errors["item_id"] = "shop.cabinet.error.duplicate"
        if errors:
            raise ValidationFailed(errors)
        order = self.orders_repo.add(
            ShopOrder(
                item_id=item.id,
                item_name=item.name,
                athlete_id=athlete_id,
                size=size or None,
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

    def cancel(self, order: ShopOrder) -> ShopOrder:
        """The account withdraws its own request while nobody has acted on it yet.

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
            )
            .values(status="cancelled", updated_at=utcnow(), updated_by=self.ctx.actor.user_id)
            .execution_options(synchronize_session=False)
        )
        changed = int(getattr(done, "rowcount", 0))
        self.session.refresh(order)
        if changed != 1:
            raise ValidationFailed({"status": "shop.cabinet.error.not_new"})
        record(
            self.session,
            "update",
            ShopOrder.__tablename__,
            order.id,
            changes={"status": ["new", "cancelled"]},
        )
        return order
