"""Demo data: a few reminder rules addressed to the club's admins (in-app only).

No Telegram chats or e-mail addresses are created: real destinations are set up by an
admin. Skipped when the club already has reminder rules.
"""

from __future__ import annotations

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.core.context import ClubContext
from app.core.models import Role, User, UserClub
from app.modules.notifications.models import ReminderRule, RuleKind

RULES = [
    ("Дні народження сьогодні", RuleKind.BIRTHDAY, 0, "08:00"),
    ("Турнір за тиждень", RuleKind.TOURNAMENT_UPCOMING, 7, "09:00"),
    ("Медична довідка: 14 днів", RuleKind.MEDICAL_EXPIRING, 14, "09:00"),
    ("Абонемент закінчується", RuleKind.MEMBERSHIP_EXPIRING, 3, "10:00"),
    ("Вітаємо з медаллю", RuleKind.RESULT_ADDED, 0, "09:00"),
]


def seed(db: Session, ctx: ClubContext, _count: int) -> None:
    exists = db.scalar(
        select(func.count(ReminderRule.id)).where(ReminderRule.club_id == ctx.club_id)
    )
    if exists:
        return
    admins = list(
        db.scalars(
            select(User.id)
            .join(UserClub, UserClub.user_id == User.id)
            .where(
                UserClub.club_id == ctx.club_id,
                UserClub.role == Role.ADMIN.value,
                User.deleted_at.is_(None),
            )
        )
    )
    if not admins:
        return
    for name, kind, days, at in RULES:
        db.add(
            ReminderRule(
                club_id=ctx.club_id,
                name=name,
                kind=kind.value,
                days_before=days,
                send_time=at,
                enabled=True,
                destination_ids=[],
                user_ids=admins,
                emails=[],
            )
        )
    db.flush()
