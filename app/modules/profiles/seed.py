"""Demo data: four fake coaches with profiles and assignment history (one former coach).

Reuses the ``demo.coach1``/``demo.coach2`` users of ``seed-demo`` and adds two more with an
unusable random password (they are not meant to log in; an admin can reset it).
"""

from __future__ import annotations

import random
import secrets
from datetime import date, timedelta

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.auth.passwords import hash_password
from app.core.context import ClubContext
from app.core.db import utcnow
from app.core.models import Role, User, UserClub
from app.modules.athletes.models import MemberClub
from app.modules.athletes.service import DisciplineService, MemberClubService
from app.modules.profiles.models import CoachAssignment, UserProfile

BIOS = [
    "Демо-профіль. Тренує з 2012 року, учасник чемпіонатів України.",
    "Демо-профіль. Майстер спорту, любить працювати з дітьми.",
    "Демо-профіль. Колишній боєць ММА, зараз тренер з грепплінгу.",
    "Демо-профіль. Тренер-викладач, суддя регіональних турнірів.",
]
HOBBIES = ["Шахи, гори", "Велоспорт, фотографія", "Риболовля", "Книги з історії, біг"]
GROUPS = [
    ["Діти 7–10", "Підлітки 11–14"],
    ["Дорослі BJJ Gi вечір"],
    ["Дорослі No-Gi ранок", "Змагальна група"],
    ["Діти 5–7"],
]


def _user(db: Session, ctx: ClubContext, username: str, name: str) -> User:
    user = db.scalar(select(User).where(User.username == username))
    if user is None:
        user = User(
            username=username,
            display_name=name,
            password_hash=hash_password(secrets.token_urlsafe(24)),
            must_change_password=True,
        )
        db.add(user)
        db.flush()
        db.add(UserClub(user_id=user.id, club_id=ctx.club_id, role=Role.COACH.value))
    return user


def seed(db: Session, ctx: ClubContext, count: int) -> None:
    if db.scalar(select(CoachAssignment.id).where(CoachAssignment.club_id == ctx.club_id)):
        return
    clubs = list(MemberClubService(db, ctx).list(active_only=True))
    disciplines = list(DisciplineService(db, ctx).list(active_only=True))
    if not clubs:
        return
    rnd = random.Random(7)
    today = ctx.today()
    users = [_user(db, ctx, f"demo.coach{i}", f"Demo Coach {i}") for i in range(1, 5)]
    for i, user in enumerate(users):
        if db.scalar(select(UserProfile.id).where(UserProfile.user_id == user.id)) is None:
            db.add(
                UserProfile(
                    club_id=ctx.club_id,
                    user_id=user.id,
                    bio=BIOS[i],
                    hobbies=HOBBIES[i],
                    phone=f"+38050{rnd.randint(1000000, 9999999)}",
                    public_email=f"coach{i + 1}@example.com",
                    birth_date=date(
                        rnd.randint(1975, 1998), rnd.randint(1, 12), rnd.randint(1, 28)
                    ),
                    contact_ways=[
                        ["telegram", "phone"],
                        ["phone", "viber", "whatsapp"],
                        ["email", "phone"],
                        ["in_app"],
                    ][i],
                    # One of them has not agreed yet: the reminder and the list show it.
                    shown_to_families_at=utcnow() if i != 2 else None,
                )
            )
    first, second = clubs[0], clubs[1 % len(clubs)]

    def assign(
        user: User, club_: MemberClub, since: date, until: date | None, groups: list[str], n: int
    ) -> None:
        a = CoachAssignment(
            club_id=ctx.club_id,
            user_id=user.id,
            member_club_id=club_.id,
            since=since,
            until=until,
            groups=groups,
            note="Демо-призначення",
        )
        a.disciplines = rnd.sample(disciplines, min(n, len(disciplines)))
        db.add(a)

    assign(users[0], first, today - timedelta(days=900), None, GROUPS[0], 2)
    assign(users[1], first, today - timedelta(days=700), today - timedelta(days=180), GROUPS[1], 1)
    assign(users[1], second, today - timedelta(days=179), None, GROUPS[1], 2)
    assign(users[2], second, today - timedelta(days=400), None, GROUPS[2], 1)
    # A former coach: the history stays visible with "show former coaches".
    assign(users[3], first, today - timedelta(days=1200), today - timedelta(days=90), GROUPS[3], 1)
    db.flush()
