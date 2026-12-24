"""Demo catalogue: a few items of every kind and two order requests."""

from __future__ import annotations

from decimal import Decimal

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.context import ClubContext
from app.modules.athletes.models import Athlete, AthleteStatus
from app.modules.shop.models import ShopItem, ShopOrder, ShopSize

# name, category, price, sizes, availability, description
DEMO = (
    ("Кімоно BJJ біле", "kimono", "2400", "A0, A1, A2, A3, A4", "to_order", "Щільність 450 г."),
    ("Кімоно BJJ дитяче", "kimono", "1650", "M0, M1, M2, M3", "to_order", None),
    ("Пояс BJJ", "belt", "350", "A1, A2, A3, A4", "in_stock", "Білий, синій, пурпуровий."),
    ("Рашгард клубний", "rashguard", "950", "XS, S, M, L, XL", "in_stock", "З логотипом клубу."),
    ("Шорти для грепплінгу", "shorts", "1100", "S, M, L, XL", "to_order", None),
    ("Рукавиці MMA", "gloves", "1300", "S/M, L/XL", "to_order", None),
    ("Капа", "protection", "180", None, "in_stock", "Одношарова, з футляром."),
    ("Клубна футболка", "merch", "450", "S, M, L, XL, XXL", "in_stock", None),
    ("Сумка для екіпірування", "other", None, None, "out", None),
)


def seed(db: Session, ctx: ClubContext, count: int) -> None:
    if db.scalar(select(ShopItem.id).where(ShopItem.club_id == ctx.club_id).limit(1)):
        return
    items = []
    for i, (name, category, price, sizes, availability, description) in enumerate(DEMO):
        item = ShopItem(
            club_id=ctx.club_id,
            name=name,
            category=category,
            price=Decimal(price) if price else None,
            availability=availability,
            count_stock=availability == "in_stock",
            description=description,
            sort_order=i * 10,
        )
        db.add(item)
        db.flush()
        for n, size in enumerate(sizes.split(", ") if sizes else [""]):
            # What is in stock is counted; the numbers differ, one size is gone.
            stock = (4, 0, 7, 3, 2)[(i + n) % 5] if item.count_stock else 0
            db.add(
                ShopSize(club_id=ctx.club_id, item_id=item.id, name=size, position=n, stock=stock)
            )
        items.append(item)
    db.flush()
    athletes = db.scalars(
        select(Athlete)
        .where(
            Athlete.club_id == ctx.club_id,
            Athlete.deleted_at.is_(None),
            Athlete.status == AthleteStatus.ACTIVE.value,
        )
        .order_by(Athlete.sort_name)
        .limit(2)
    ).all()
    for athlete, item, status in zip(
        athletes, (items[3], items[0]), ("new", "ordered"), strict=False
    ):
        db.add(
            ShopOrder(
                club_id=ctx.club_id,
                item_id=item.id,
                item_name=item.name,
                athlete_id=athlete.id,
                size=item.size_list[1],
                quantity=1,
                price=item.price,
                currency=item.currency,
                status=status,
            )
        )
