"""Demo memberships: fake plans and a mix of active, expiring, expired and frozen
memberships with full, partial and missing payments."""

from __future__ import annotations

import random
from datetime import date, timedelta
from decimal import Decimal

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.context import ClubContext
from app.modules.athletes.models import Athlete, AthleteStatus
from app.modules.membership.domain import period_end
from app.modules.membership.models import Membership, MembershipPlan, Payment, PaymentMethod

DEMO_PLANS = [
    ("Місячний абонемент", Decimal("1200"), 1, None),
    ("Квартальний абонемент", Decimal("3300"), 3, None),
    ("8 тренувань", Decimal("900"), 1, 8),
    ("Дитячий місячний", Decimal("950"), 1, None),
]


def seed(db: Session, ctx: ClubContext, count: int) -> None:
    rng = random.Random()  # noqa: S311 - demo data
    today = date.today()
    plans = list(
        db.scalars(
            select(MembershipPlan).where(
                MembershipPlan.club_id == ctx.club_id, MembershipPlan.deleted_at.is_(None)
            )
        )
    )
    if not plans:
        for i, (name, price, months, sessions) in enumerate(DEMO_PLANS):
            p = MembershipPlan(
                club_id=ctx.club_id,
                name=name,
                price=price,
                currency="UAH",
                duration_months=months,
                sessions_count=sessions,
                sort_order=i,
            )
            db.add(p)
            plans.append(p)
        db.flush()
    athletes = db.scalars(
        select(Athlete).where(
            Athlete.club_id == ctx.club_id,
            Athlete.deleted_at.is_(None),
            Athlete.status != AthleteStatus.LEFT.value,
        )
    ).all()
    for a in athletes:
        if rng.random() < 0.12:
            continue  # no membership at all
        plan = rng.choice(plans)
        scenario = rng.choices(["active", "expiring", "expired", "frozen"], [55, 15, 22, 8])[0]
        months = plan.duration_months or 1
        if scenario == "expiring":
            end = today + timedelta(days=rng.randint(0, 7))
            start = end - timedelta(days=30 * months - 1)
        elif scenario == "expired":
            end = today - timedelta(days=rng.randint(1, 45))
            start = end - timedelta(days=30 * months - 1)
        else:
            start = today - timedelta(days=rng.randint(0, 20))
            end = period_end(start, months)
        # A previous, fully paid period gives the payment history some depth.
        if rng.random() < 0.5:
            prev_end = start - timedelta(days=1)
            prev = Membership(
                club_id=ctx.club_id,
                athlete_id=a.id,
                plan_id=plan.id,
                start_date=prev_end - timedelta(days=30 * months - 1),
                end_date=prev_end,
                price=plan.price,
                currency=plan.currency,
            )
            db.add(prev)
            db.flush()
            _pay(db, ctx, prev, plan.price, prev.start_date, rng)
        m = Membership(
            club_id=ctx.club_id,
            athlete_id=a.id,
            plan_id=plan.id,
            start_date=start,
            end_date=end,
            price=plan.price,
            currency=plan.currency,
            frozen=scenario == "frozen",
            note="Травма, пауза" if scenario == "frozen" else None,
        )
        db.add(m)
        db.flush()
        roll = rng.random()
        if roll < 0.65:
            _pay(db, ctx, m, plan.price, min(start, today), rng)
        elif roll < 0.85:
            _pay(db, ctx, m, (plan.price / 2).quantize(Decimal("1")), min(start, today), rng)
    db.flush()


def _pay(
    db: Session, ctx: ClubContext, m: Membership, amount: Decimal, on: date, rng: random.Random
) -> None:
    db.add(
        Payment(
            club_id=ctx.club_id,
            membership_id=m.id,
            athlete_id=m.athlete_id,
            paid_on=on,
            amount=amount,
            method=rng.choice(list(PaymentMethod)).value,
        )
    )
