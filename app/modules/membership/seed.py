"""Demo memberships: fake plans and a mix of active, expiring, expired and frozen
memberships with full, partial and missing payments. A few athletes get a membership for
eight trainings in each state of the count: some trainings left, one or two left, used
up and one training over the limit. A frozen membership has an open freeze period that
started a few days ago; some active ones have a past period (an illness), so that the
history and the longer term can be seen."""

from __future__ import annotations

import random
from datetime import date, timedelta
from decimal import Decimal

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.context import ClubContext
from app.modules.athletes.models import Athlete, AthleteStatus
from app.modules.athletes.training import training_visits
from app.modules.membership.domain import period_end
from app.modules.membership.models import (
    Membership,
    MembershipFreeze,
    MembershipPlan,
    Payment,
    PaymentMethod,
)

DEMO_PLANS = [
    ("Місячний абонемент", Decimal("1200"), 1, None),
    ("Квартальний абонемент", Decimal("3300"), 3, None),
    ("8 тренувань", Decimal("900"), 1, 8),
    ("Дитячий місячний", Decimal("950"), 1, None),
]
# The states of the count to show: (trainings used on the day of seeding, days since the
# membership started). One over the number means "over the limit".
SHOWCASE = ((9, 14), (8, 14), (6, 14), (3, 7))


def seed(db: Session, ctx: ClubContext, count: int) -> None:
    rng = random.Random()
    today = ctx.today()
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
                counts_private=sessions is not None,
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
    showcase = _showcase(db, ctx, list(athletes), plans, today, rng)
    frozen = False  # the first athlete is frozen, so the demo always has a freeze period
    for a in athletes:
        if a.id in showcase:
            continue
        if frozen and rng.random() < 0.12:
            continue  # no membership at all
        plan = rng.choice(plans)
        scenario = rng.choices(["active", "expiring", "expired", "frozen"], [55, 15, 22, 8])[0]
        if not frozen:
            scenario, frozen = "frozen", True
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
                sessions_total=plan.sessions_count,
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
            sessions_total=plan.sessions_count,
        )
        db.add(m)
        db.flush()
        if scenario == "frozen":
            # Frozen since a few days ago (inside the term), until somebody ends it.
            since = max(start, today - timedelta(days=rng.randint(1, 10)))
            db.add(_freeze(ctx, m, since, None, "Травма"))
        elif scenario == "active" and start <= today - timedelta(days=8) and rng.random() < 0.3:
            ill = start + timedelta(days=2)
            db.add(_freeze(ctx, m, ill, ill + timedelta(days=rng.randint(2, 4)), "Хвороба"))
        roll = rng.random()
        if roll < 0.65:
            _pay(db, ctx, m, plan.price, min(start, today), rng)
        elif roll < 0.85:
            _pay(db, ctx, m, (plan.price / 2).quantize(Decimal("1")), min(start, today), rng)
    db.flush()


def _showcase(
    db: Session,
    ctx: ClubContext,
    athletes: list[Athlete],
    plans: list[MembershipPlan],
    today: date,
    rng: random.Random,
) -> set[str]:
    """Give the athletes who train most a membership for a number of trainings in each
    state of the count. What is used comes from the demo attendance (seeded before this
    module); "used before" fills the rest, so the picture is the same on every run. A
    training over the limit needs a real mark: without attendance that membership is
    only used up."""
    plan = next((p for p in plans if p.sessions_count), None)
    if plan is None or plan.sessions_count is None or not athletes:
        return set()
    total = plan.sessions_count
    since = today - timedelta(days=max(days for _used, days in SHOWCASE))
    visits = training_visits(db, ctx.club_id, [a.id for a in athletes], since, today) or []
    regulars = sorted(athletes, key=lambda a: -sum(1 for v in visits if v.athlete_id == a.id))
    done: set[str] = set()
    for a, (used, days) in zip(regulars, SHOWCASE, strict=False):
        start = today - timedelta(days=days)
        marks = sum(1 for v in visits if v.athlete_id == a.id and v.on >= start and not v.private)
        m = Membership(
            club_id=ctx.club_id,
            athlete_id=a.id,
            plan_id=plan.id,
            start_date=start,
            end_date=today + timedelta(days=21),
            price=plan.price,
            currency=plan.currency,
            sessions_total=total,
            sessions_before=min(max(used - marks, 0), total),
        )
        db.add(m)
        db.flush()
        _pay(db, ctx, m, plan.price, start, rng)
        done.add(a.id)
    return done


def _freeze(
    ctx: ClubContext, m: Membership, start: date, end: date | None, reason: str
) -> MembershipFreeze:
    return MembershipFreeze(
        club_id=ctx.club_id, membership_id=m.id, start_date=start, end_date=end, reason=reason
    )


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
