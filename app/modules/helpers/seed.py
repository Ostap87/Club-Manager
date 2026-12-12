"""Demo helpers: a few entries in the admin's own list (one linked to an athlete) and a
read-only share of that list with the first demo coach."""

from __future__ import annotations

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.context import ClubContext
from app.core.models import PermissionGrant, User, UserClub
from app.modules.athletes.domain import normalize_phone
from app.modules.athletes.models import Athlete
from app.modules.helpers.models import Helper, HelperShare, ShareLevel
from app.modules.helpers.service import HELPER

DEMO = (
    ("Олена", "Демченко", "+380500000101", "olena_demo", None, ["competitions", "media"]),
    ("Андрій", "Тестовий", "+380670000102", None, "driver.demo@example.com", ["transport"]),
    ("Ірина", "Прикладна", None, "iryna_demo", "iryna.demo@example.com", ["purchases", "orders"]),
    ("Максим", "Демо", "+380930000104", None, None, ["finance", "other"]),
)


def _phone(raw: str | None) -> str | None:
    try:
        return normalize_phone(raw)
    except ValueError:
        return None


def seed(db: Session, ctx: ClubContext, count: int) -> None:
    owner = ctx.actor.user_id
    if owner is None:
        return
    if db.scalar(select(Helper.id).where(Helper.club_id == ctx.club_id).limit(1)):
        return
    for first, last, phone, tg, email, areas in DEMO:
        db.add(
            Helper(
                club_id=ctx.club_id,
                owner_user_id=owner,
                first_name=first,
                last_name=last,
                phone=_phone(phone),
                telegram=tg,
                email=email,
                areas=areas,
                notes="Демо-запис",
            )
        )
    athlete = db.scalar(
        select(Athlete)
        .where(Athlete.club_id == ctx.club_id, Athlete.deleted_at.is_(None))
        .order_by(Athlete.sort_name)
        .limit(1)
    )
    if athlete is not None:
        db.add(
            Helper(
                club_id=ctx.club_id,
                owner_user_id=owner,
                first_name=athlete.first_name,
                last_name=athlete.last_name,
                areas=["transport", "media"],
                notes="Демо: спортсмен, який допомагає з поїздками",
                athlete_id=athlete.id,
            )
        )
    coaches = {
        u.username: u
        for u in db.scalars(
            select(User)
            .join(UserClub, UserClub.user_id == User.id)
            .where(
                UserClub.club_id == ctx.club_id,
                User.username.in_(("demo.coach1", "demo.coach2")),
            )
        )
    }
    coach = coaches.get("demo.coach1")
    if coach is not None:
        db.add(
            HelperShare(
                club_id=ctx.club_id,
                owner_user_id=owner,
                grantee_user_id=coach.id,
                level=ShareLevel.READ.value,
            )
        )
    # Demo coaches get the module (own list + shared lists); real coaches start at "none".
    for u in coaches.values():
        has_grant = db.scalar(
            select(PermissionGrant.id).where(
                PermissionGrant.club_id == ctx.club_id,
                PermissionGrant.user_id == u.id,
                PermissionGrant.resource == HELPER,
            )
        )
        if not has_grant:
            db.add(
                PermissionGrant(club_id=ctx.club_id, user_id=u.id, resource=HELPER, level="write")
            )
    db.flush()
