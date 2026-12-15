"""Club shop: a catalogue of gear and merchandise (kimonos, belts, rashguards, gloves,
club T-shirts) and the requests to order them. It is not a till: no stock counting and
no payments, only what is on offer, who asked for what and how far the order got."""

from __future__ import annotations

from decimal import Decimal

from sqlalchemy import Boolean, ForeignKey, Index, Integer, Numeric, String, Text, text
from sqlalchemy.orm import Mapped, mapped_column

from app.core.db import Base, BusinessModel


class ShopItem(BusinessModel, Base):
    __tablename__ = "shop_item"
    __table_args__ = (
        # The club's own code of the item: what makes a second import update the same item.
        Index(
            "uq_shop_item_club_code",
            "club_id",
            "code",
            unique=True,
            sqlite_where=text("deleted_at IS NULL AND code IS NOT NULL"),
            postgresql_where=text("deleted_at IS NULL AND code IS NOT NULL"),
        ),
    )
    __audit_exclude__ = frozenset({"photo_thumb_key", "photo_sha256"})

    # Upper-case letters, digits, ".", "_" and "-" ("KIM-A-WHITE"); None: no code.
    code: Mapped[str | None] = mapped_column(String(40), nullable=True)
    name: Mapped[str] = mapped_column(String(160))
    category: Mapped[str] = mapped_column(String(24), default="other")
    description: Mapped[str | None] = mapped_column(Text, nullable=True)
    # None: the price is told on request.
    price: Mapped[Decimal | None] = mapped_column(Numeric(10, 2), nullable=True)
    currency: Mapped[str] = mapped_column(String(3), default="UAH")
    # What can be chosen when ordering, as typed: "S, M, L" or "A1, A2, A3"; None: one size.
    sizes: Mapped[str | None] = mapped_column(String(200), nullable=True)
    # in_stock | to_order | out
    availability: Mapped[str] = mapped_column(String(16), default="to_order")
    photo_key: Mapped[str | None] = mapped_column(String(255), nullable=True)
    photo_thumb_key: Mapped[str | None] = mapped_column(String(255), nullable=True)
    # SHA-256 of the photo file as uploaded: a second import of the same photo is no change.
    photo_sha256: Mapped[str | None] = mapped_column(String(64), nullable=True)
    # False: taken off the catalogue (nothing is deleted; its orders stay).
    is_active: Mapped[bool] = mapped_column(Boolean, default=True)
    sort_order: Mapped[int] = mapped_column(Integer, default=0)

    @property
    def size_list(self) -> list[str]:
        return [s.strip() for s in (self.sizes or "").split(",") if s.strip()]


class ShopOrder(BusinessModel, Base):
    """A request to order an item for an athlete (or for somebody named in ``customer``).
    The name and the price are copied from the item: the order says what was agreed."""

    __tablename__ = "shop_order"
    __table_args__ = (Index("ix_shop_order_club_status", "club_id", "status"),)

    item_id: Mapped[str | None] = mapped_column(
        String(26), ForeignKey("shop_item.id", ondelete="SET NULL"), nullable=True
    )
    item_name: Mapped[str] = mapped_column(String(160))
    athlete_id: Mapped[str | None] = mapped_column(
        String(26), ForeignKey("athlete.id", ondelete="SET NULL"), nullable=True, index=True
    )
    # Who it is for when it is not an athlete of the club (a parent, a guest).
    customer: Mapped[str | None] = mapped_column(String(160), nullable=True)
    size: Mapped[str | None] = mapped_column(String(40), nullable=True)
    quantity: Mapped[int] = mapped_column(Integer, default=1)
    price: Mapped[Decimal | None] = mapped_column(Numeric(10, 2), nullable=True)  # for one
    currency: Mapped[str] = mapped_column(String(3), default="UAH")
    # new | ordered | ready | issued | cancelled
    status: Mapped[str] = mapped_column(String(16), default="new")
    paid: Mapped[bool] = mapped_column(Boolean, default=False)
    note: Mapped[str | None] = mapped_column(Text, nullable=True)

    @property
    def total(self) -> Decimal | None:
        return self.price * self.quantity if self.price is not None else None
