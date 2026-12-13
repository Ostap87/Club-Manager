"""Demo club page: a short description and made-up contacts (example.com, 555 numbers)."""

from __future__ import annotations

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.context import ClubContext
from app.modules.clubinfo.models import ClubInfo


def seed(db: Session, ctx: ClubContext, count: int) -> None:
    if db.scalar(select(ClubInfo.id).where(ClubInfo.club_id == ctx.club_id).limit(1)):
        return
    db.add(
        ClubInfo(
            club_id=ctx.club_id,
            about=(
                "Демонстраційний клуб єдиноборств: ММА, грепплінг і бразильське джиу-джитсу "
                "для дітей і дорослих."
            ),
            history="Клуб засновано 2015 року. Цей текст — приклад; замініть його своїм.",
            address="м. Прикладне, вул. Спортивна, 1",
            phone="+380 50 000 01 00",
            email="club.demo@example.com",
            website="https://club.example.com",
            telegram="https://t.me/club_demo",
            instagram="https://www.instagram.com/club_demo",
            viber="+380 50 000 01 00",
            contacts=[
                {
                    "name": "Демо Адміністратор",
                    "role": "Запис у клуб",
                    "phone": "+380 50 000 01 01",
                },
                {"name": "Демо Тренер", "role": "Дитячі групи", "phone": "+380 67 000 01 02"},
            ],
        )
    )
