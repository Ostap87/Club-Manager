"""Demo insurance policies (fake providers and numbers)."""

from __future__ import annotations

import random
from datetime import date, timedelta

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.context import ClubContext
from app.modules.athletes.models import Athlete
from app.modules.competitions.models import Registration, Tournament
from app.modules.insurance.models import InsurancePolicy

DEMO_PROVIDERS = ("Демо-Страх", "Спорт-Захист (демо)", "Тестова страхова")


def seed(db: Session, ctx: ClubContext, count: int) -> None:
    if db.scalar(select(InsurancePolicy.id).where(InsurancePolicy.club_id == ctx.club_id).limit(1)):
        return
    rng = random.Random(23)
    today = date.today()
    athletes = list(
        db.scalars(
            select(Athlete).where(
                Athlete.club_id == ctx.club_id,
                Athlete.deleted_at.is_(None),
                Athlete.status == "active",
            )
        )
    )

    def policy(a: Athlete, start: date, end: date, tournament_id: str | None = None) -> None:
        db.add(
            InsurancePolicy(
                club_id=ctx.club_id,
                athlete_id=a.id,
                provider=rng.choice(DEMO_PROVIDERS),
                policy_number=f"DEMO-{rng.randint(100000, 999999)}",
                valid_from=start,
                valid_until=end,
                tournament_id=tournament_id,
            )
        )

    for a in athletes:
        roll = rng.random()
        if roll < 0.55:  # valid annual policy
            start = today - timedelta(days=rng.randint(10, 300))
            policy(a, start, start + timedelta(days=364))
        elif roll < 0.7:  # expiring soon
            end = today + timedelta(days=rng.randint(1, 28))
            policy(a, end - timedelta(days=364), end)
        elif roll < 0.85:  # expired
            end = today - timedelta(days=rng.randint(5, 120))
            policy(a, end - timedelta(days=364), end)
    # A few one-off policies bought for an upcoming tournament.
    regs = db.execute(
        select(Registration, Tournament)
        .join(Tournament, Tournament.id == Registration.tournament_id)
        .where(Registration.club_id == ctx.club_id, Tournament.starts_on >= today)
    ).all()
    by_id = {a.id: a for a in athletes}
    for reg, t in regs[::3]:
        a = by_id.get(reg.athlete_id)
        if a is not None:
            policy(a, t.starts_on, t.last_day, t.id)
    db.flush()
