"""Demo equipment: a few things, one given out, one overdue, one returned."""

from __future__ import annotations

from datetime import timedelta
from decimal import Decimal

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.context import ClubContext
from app.modules.athletes.models import Athlete, AthleteStatus
from app.modules.equipment.models import EquipmentIssue, EquipmentItem

# name, kind, size, inventory number, condition
DEMO = (
    ("Кімоно біле", "kimono", "A2", "КІМ-01", "good"),
    ("Кімоно біле", "kimono", "A3", "КІМ-02", "worn"),
    ("Рукавиці MMA", "gloves", "M", "РУК-01", "good"),
    ("Рукавиці MMA", "gloves", "L", "РУК-02", "new"),
    ("Шолом", "helmet", "M", "ШОЛ-01", "good"),
    ("Захист гомілки", "shin_guards", "L", "ЗАХ-01", "damaged"),
    ("Лапи тренерські", "pads", None, None, "good"),
)


def seed(db: Session, ctx: ClubContext, count: int) -> None:
    if db.scalar(select(EquipmentItem.id).where(EquipmentItem.club_id == ctx.club_id).limit(1)):
        return
    items = [
        EquipmentItem(
            club_id=ctx.club_id,
            name=name,
            kind=kind,
            size=size,
            inventory_number=number,
            condition=condition,
        )
        for name, kind, size, number, condition in DEMO
    ]
    db.add_all(items)
    db.flush()
    athletes = db.scalars(
        select(Athlete)
        .where(
            Athlete.club_id == ctx.club_id,
            Athlete.deleted_at.is_(None),
            Athlete.status == AthleteStatus.ACTIVE.value,
        )
        .order_by(Athlete.sort_name)
        .limit(3)
    ).all()
    today = ctx.today()
    # issued and due (days from today), returned
    plan = ((items[0], -10, 20, None), (items[2], -40, -5, None), (items[4], -30, -9, -10))
    for athlete, (item, issued, due, returned) in zip(athletes, plan, strict=False):
        db.add(
            EquipmentIssue(
                club_id=ctx.club_id,
                item_id=item.id,
                athlete_id=athlete.id,
                issued_on=today + timedelta(days=issued),
                due_on=today + timedelta(days=due),
                deposit=Decimal("500"),
                returned_on=today + timedelta(days=returned) if returned else None,
                returned_condition="good" if returned else None,
            )
        )
    db.flush()
