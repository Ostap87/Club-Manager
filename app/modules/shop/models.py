"""Club shop: a catalogue of gear and merchandise (kimonos, belts, rashguards, gloves,
club T-shirts), how many of each size are left, and the requests to order them. It is not
a till: what is on offer, who asked for what, how far the order got, when and how it was
paid.

A row of ``ShopOrder`` is one item of one size. Several things ordered together are several
rows with the same ``basket_id``: each keeps its own way (one may be ready weeks before the
other), the pages show them as one order.

The number left is kept per size (``ShopSize``) and only for an item that counts
(``ShopItem.count_stock``); an item with no sizes has one row with an empty name. What can
be had now is worked out from the two (``ShopSize.state``), never stored."""

from __future__ import annotations

from datetime import date
from decimal import Decimal

from sqlalchemy import (
    Boolean,
    CheckConstraint,
    Date,
    ForeignKey,
    Index,
    Integer,
    Numeric,
    String,
    Text,
    text,
)
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.core.db import Base, BusinessModel

IN_STOCK, TO_ORDER, OUT = "in_stock", "to_order", "out"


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
    # False: nobody counts, ``availability`` is what the club says about the item. True:
    # the number left decides, and ``availability`` says what comes after the last one:
    # "to_order" goes on taking requests, anything else does not.
    count_stock: Mapped[bool] = mapped_column(Boolean, default=False)
    # in_stock | to_order | out
    availability: Mapped[str] = mapped_column(String(16), default=TO_ORDER)
    # About when what is "to order" should arrive; a size may have a day of its own.
    expected_on: Mapped[date | None] = mapped_column(Date, nullable=True)
    photo_key: Mapped[str | None] = mapped_column(String(255), nullable=True)
    photo_thumb_key: Mapped[str | None] = mapped_column(String(255), nullable=True)
    # SHA-256 of the photo file as uploaded: a second import of the same photo is no change.
    photo_sha256: Mapped[str | None] = mapped_column(String(64), nullable=True)
    # False: taken off the catalogue (nothing is deleted; its orders stay).
    is_active: Mapped[bool] = mapped_column(Boolean, default=True)
    sort_order: Mapped[int] = mapped_column(Integer, default=0)

    # The live rows in their order; one with an empty name when the item has no sizes.
    size_rows: Mapped[list[ShopSize]] = relationship(
        primaryjoin="and_(ShopItem.id == ShopSize.item_id, ShopSize.deleted_at.is_(None))",
        order_by="ShopSize.position, ShopSize.id",
        viewonly=True,
        lazy="selectin",
    )

    # The photos besides the main one, in their order.
    more_photos: Mapped[list[ShopPhoto]] = relationship(
        primaryjoin="and_(ShopItem.id == ShopPhoto.item_id, ShopPhoto.deleted_at.is_(None))",
        order_by="ShopPhoto.position, ShopPhoto.id",
        viewonly=True,
        lazy="selectin",
    )

    @property
    def photo_marks(self) -> set[str]:
        """The marks of all its photos: the same file is told by them."""
        main = {self.photo_sha256} if self.photo_key and self.photo_sha256 else set()
        return main | {p.photo_sha256 for p in self.more_photos}

    @property
    def size_list(self) -> list[str]:
        """The names to choose from; empty: one size."""
        return [s.name for s in self.size_rows if s.name]

    @property
    def sizes(self) -> str | None:
        """The names as they are typed in the form: "S, M, L"."""
        return ", ".join(self.size_list) or None

    @property
    def state(self) -> str:
        """What can be had now, the best of the sizes: in_stock | to_order | out."""
        states = {s.state(self) for s in self.size_rows}
        return next((s for s in (IN_STOCK, TO_ORDER) if s in states), OUT)

    @property
    def stock(self) -> int | None:
        """How many are left in all sizes; None: nobody counts."""
        return sum(s.stock for s in self.size_rows) if self.count_stock else None

    def late(self, today: date) -> list[ShopSize]:
        """The sizes that should have arrived by now and are still awaited."""
        return [
            s
            for s in self.size_rows
            if s.state(self) == TO_ORDER and (day := s.expected(self)) is not None and day < today
        ]

    def expected(self, today: date) -> date | None:
        """The nearest day still ahead when something awaited should arrive."""
        days = [s.expected(self) for s in self.size_rows if s.state(self) == TO_ORDER]
        return min((d for d in days if d is not None and d >= today), default=None)


class ShopPhoto(BusinessModel, Base):
    """One more photo of an item; the main one, shown in the catalogue, is on the item."""

    __tablename__ = "shop_photo"
    __audit_exclude__ = frozenset({"photo_thumb_key", "photo_sha256"})

    item_id: Mapped[str] = mapped_column(
        String(26), ForeignKey("shop_item.id", ondelete="CASCADE"), index=True
    )
    photo_key: Mapped[str] = mapped_column(String(255))
    photo_thumb_key: Mapped[str] = mapped_column(String(255))
    photo_sha256: Mapped[str] = mapped_column(String(64))
    position: Mapped[int] = mapped_column(Integer, default=0)


class ShopBasketLine(BusinessModel, Base):
    """What an account has chosen and not asked for yet. Nothing is reserved by it, and
    nobody else sees it; the line goes when the order is made."""

    __tablename__ = "shop_basket_line"
    __audited__ = False
    __table_args__ = (
        CheckConstraint("quantity >= 1", name="quantity_positive"),
        Index("uq_shop_basket_line_user_size", "user_id", "size_id", unique=True),
    )

    user_id: Mapped[str] = mapped_column(String(26), ForeignKey("user.id", ondelete="CASCADE"))
    item_id: Mapped[str] = mapped_column(
        String(26), ForeignKey("shop_item.id", ondelete="CASCADE"), index=True
    )
    size_id: Mapped[str] = mapped_column(
        String(26), ForeignKey("shop_size.id", ondelete="CASCADE"), index=True
    )
    quantity: Mapped[int] = mapped_column(Integer, default=1)


class ShopSize(BusinessModel, Base):
    """One size of an item: how many are left, whether it is awaited, whom it fits."""

    __tablename__ = "shop_size"
    __table_args__ = (
        CheckConstraint("stock >= 0", name="stock_not_negative"),
        Index(
            "uq_shop_size_item_name",
            "item_id",
            "name",
            unique=True,
            sqlite_where=text("deleted_at IS NULL"),
            postgresql_where=text("deleted_at IS NULL"),
        ),
    )

    item_id: Mapped[str] = mapped_column(
        String(26), ForeignKey("shop_item.id", ondelete="CASCADE"), index=True
    )
    name: Mapped[str] = mapped_column(String(200), default="")  # "": the item has no sizes
    position: Mapped[int] = mapped_column(Integer, default=0)
    # Lying free in the club: what was put aside for an order is not in it.
    stock: Mapped[int] = mapped_column(Integer, default=0)
    # Different from the item: in_stock | to_order | out; None: as the item says.
    availability: Mapped[str | None] = mapped_column(String(16), nullable=True)
    expected_on: Mapped[date | None] = mapped_column(Date, nullable=True)
    # The table of sizes, as typed: "160-170", "55-65", "10".
    height: Mapped[str | None] = mapped_column(String(40), nullable=True)
    weight: Mapped[str | None] = mapped_column(String(40), nullable=True)
    ounces: Mapped[str | None] = mapped_column(String(40), nullable=True)

    def state(self, item: ShopItem) -> str:
        """in_stock | to_order | out: what somebody who asks now is told."""
        if not item.count_stock:
            return self.availability or item.availability
        if self.stock > 0:
            return IN_STOCK
        return TO_ORDER if self.awaits_more(item) else OUT

    def awaits_more(self, item: ShopItem) -> bool:
        """Of an item that counts: requests are taken after the last one too. "In stock"
        said about a size while nobody counted says nothing here: the number does."""
        said = self.availability if self.availability != IN_STOCK else None
        return (said or item.availability) == TO_ORDER

    def expected(self, item: ShopItem) -> date | None:
        return self.expected_on or item.expected_on


class ShopStockMove(BusinessModel, Base):
    """Why the number of a size changed. Written with the change and never edited: the
    history on the item's page of stock. The change log records the number itself."""

    __tablename__ = "shop_stock_move"
    __audited__ = False
    __table_args__ = (Index("ix_shop_stock_move_item_created", "item_id", "created_at"),)

    item_id: Mapped[str] = mapped_column(String(26), ForeignKey("shop_item.id", ondelete="CASCADE"))
    size_id: Mapped[str] = mapped_column(
        String(26), ForeignKey("shop_size.id", ondelete="CASCADE"), index=True
    )
    size_name: Mapped[str] = mapped_column(String(200), default="")
    # received | corrected | taken | returned
    kind: Mapped[str] = mapped_column(String(16))
    delta: Mapped[int] = mapped_column(Integer)
    after: Mapped[int] = mapped_column(Integer)
    note: Mapped[str | None] = mapped_column(String(200), nullable=True)
    order_id: Mapped[str | None] = mapped_column(
        String(26), ForeignKey("shop_order.id", ondelete="SET NULL"), nullable=True, index=True
    )


class ShopOrder(BusinessModel, Base):
    """A request to order an item for an athlete (or for somebody named in ``customer``).
    The name and the price are copied from the item: the order says what was agreed."""

    __tablename__ = "shop_order"
    __table_args__ = (
        Index("ix_shop_order_club_status", "club_id", "status"),
        Index("ix_shop_order_club_paid_on", "club_id", "paid_on"),
    )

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
    # The row of the size, whose name may change later; None: an order of before 1.5.0.
    size_id: Mapped[str | None] = mapped_column(
        String(26), ForeignKey("shop_size.id", ondelete="SET NULL"), nullable=True, index=True
    )
    quantity: Mapped[int] = mapped_column(Integer, default=1)
    # How many it holds of the number left; 0: not put aside yet, or nobody counts.
    stock_taken: Mapped[int] = mapped_column(Integer, default=0)
    price: Mapped[Decimal | None] = mapped_column(Numeric(10, 2), nullable=True)  # for one
    currency: Mapped[str] = mapped_column(String(3), default="UAH")
    # new | ordered | ready | issued | cancelled
    status: Mapped[str] = mapped_column(String(16), default="new")
    # The same in the rows ordered together; None: ordered alone.
    basket_id: Mapped[str | None] = mapped_column(String(26), nullable=True, index=True)
    paid: Mapped[bool] = mapped_column(Boolean, default=False)
    # None on a paid order: it was marked before 1.5.0, or nobody said.
    paid_on: Mapped[date | None] = mapped_column(Date, nullable=True)
    # cash | card | transfer | other
    paid_method: Mapped[str | None] = mapped_column(String(16), nullable=True)
    note: Mapped[str | None] = mapped_column(Text, nullable=True)

    @property
    def total(self) -> Decimal | None:
        return self.price * self.quantity if self.price is not None else None
