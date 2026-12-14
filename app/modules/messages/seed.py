"""Demo messages: two announcements and a short thread with the first athlete."""

from __future__ import annotations

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.context import ClubContext
from app.modules.athletes.models import Athlete, AthleteStatus
from app.modules.messages.models import CabinetAnnouncement, CabinetMessage

NEWS = (
    (
        "Клубні збори",
        "У суботу об 11:00 запрошуємо спортсменів і батьків на збори в залі 1.\n"
        "Обговоримо розклад на наступний місяць і найближчі турніри.",
    ),
    (
        "Медичні довідки",
        "Нагадуємо: без чинної медичної довідки до змагань не допускають. "
        "Перевірте термін у своєму кабінеті.",
    ),
)
THREAD = (
    (False, "Добрий день! Чи буде тренування в п'ятницю?"),
    (True, "Добрий день! Так, за розкладом. Чекаємо."),
)


def seed(db: Session, ctx: ClubContext, count: int) -> None:
    if db.scalar(
        select(CabinetAnnouncement.id).where(CabinetAnnouncement.club_id == ctx.club_id).limit(1)
    ):
        return
    author = "Адміністрація клубу"
    for title, body in NEWS:
        db.add(
            CabinetAnnouncement(
                club_id=ctx.club_id, title=title, body=body, audience="all", author_name=author
            )
        )
    athlete = db.scalars(
        select(Athlete)
        .where(
            Athlete.club_id == ctx.club_id,
            Athlete.deleted_at.is_(None),
            Athlete.status == AthleteStatus.ACTIVE.value,
        )
        .order_by(Athlete.sort_name)
        .limit(1)
    ).first()
    if athlete is None:
        return
    for from_staff, body in THREAD:
        db.add(
            CabinetMessage(
                club_id=ctx.club_id,
                athlete_id=athlete.id,
                author_name=author if from_staff else athlete.short_name,
                from_staff=from_staff,
                body=body,
            )
        )
