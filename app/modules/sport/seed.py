"""Demo data: reference weight categories and fictional federation memberships."""

from __future__ import annotations

import random
from datetime import date
from decimal import Decimal

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.context import ClubContext
from app.modules.athletes.models import Athlete
from app.modules.sport.models import FederationMembership, WeightCategory
from app.modules.sport.service import FederationService, RankService, WeightCategoryService

# Illustrative adult gi limits (kg); the admin can replace them via CSV import.
DEMO_WEIGHTS = [
    ("Rooster", "57.5"),
    ("Light Feather", "64"),
    ("Feather", "70"),
    ("Light", "76"),
    ("Middle", "82.3"),
    ("Medium Heavy", "88.3"),
    ("Heavy", "94.3"),
    ("Super Heavy", "100.5"),
    ("Ultra Heavy", ""),
]
# A second federation's set, so the dependent lists of a membership form differ.
DEMO_WEIGHTS_AJP = [
    ("56 kg", "56"),
    ("62 kg", "62"),
    ("69 kg", "69"),
    ("77 kg", "77"),
    ("85 kg", "85"),
    ("94 kg", "94"),
    ("+94 kg", ""),
]
DEMO_SETS = (("IBJJF", DEMO_WEIGHTS), ("AJP", DEMO_WEIGHTS_AJP))


def seed(db: Session, ctx: ClubContext, count: int) -> None:
    feds = FederationService(db, ctx).list()
    RankService(db, ctx).ensure_defaults()
    weights = WeightCategoryService(db, ctx)
    if not weights.list():
        lookups = weights._lookups()
        for federation, items in DEMO_SETS:
            prev = "0"
            for i, (name, hi) in enumerate(items):
                raw = {
                    "discipline": "bjj_gi",
                    "federation": federation,
                    "sex": "male",
                    "age_group": "Adult",
                    "attire": "gi",
                    "name": name,
                    "min_kg": prev,
                    "max_kg": hi,
                    "sort_order": (i + 1) * 10,
                }
                weights.repo.add(WeightCategory(**weights.clean(raw, *lookups)))
                prev = hi or prev
    by_code = {f.code: f for f in feds if f.code}
    rng = random.Random(42)
    athletes = db.scalars(
        select(Athlete).where(Athlete.club_id == ctx.club_id, Athlete.deleted_at.is_(None))
    ).all()
    today = ctx.today()
    year = today.year
    members = _members(db, ctx)
    for a in athletes:
        if a.id in members or rng.random() < 0.4:
            continue
        codes = {d.code for d in a.disciplines}
        pick = by_code.get("ufbjj") if codes & {"bjj_gi", "bjj_nogi"} else by_code.get("vfgu")
        if pick is None:
            continue
        paid = rng.random() < 0.7
        db.add(
            FederationMembership(
                club_id=ctx.club_id,
                athlete_id=a.id,
                federation_id=pick.id,
                season=year,
                member_number=f"DEMO-{rng.randint(1000, 9999)}",
                fee_paid=paid,
                fee_paid_on=date(year, rng.randint(1, max(1, today.month)), 1) if paid else None,
                fee_amount=Decimal(rng.choice([500, 800, 1000])) if paid else None,
            )
        )
    db.flush()


def _members(db: Session, ctx: ClubContext) -> set[str]:
    return set(
        db.scalars(
            select(FederationMembership.athlete_id).where(
                FederationMembership.club_id == ctx.club_id
            )
        )
    )
