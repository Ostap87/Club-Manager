"""Demo data: fictional belt progressions, sport ranks and titles."""

from __future__ import annotations

import random
from datetime import date, timedelta

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.context import ClubContext
from app.modules.athletes.domain import is_minor
from app.modules.athletes.models import Athlete
from app.modules.regalia.models import RankAward, Title, TitleKind
from app.modules.sport.service import RankService

ADULT_BELTS = ("white", "blue", "purple", "brown")
KIDS_BELTS = ("white", "grey_white", "grey", "yellow_white", "yellow")
SPORT_RANKS = ("r3", "r2", "r1", "kms", "ms")
DEMO_COACHES = ("Тренер Демо", "Професор Приклад")
DEMO_TITLES = (
    "Чемпіон демо-кубка",
    "Призер відкритого демо-турніру",
    "Найкращий технік сезону (демо)",
)


def seed(db: Session, ctx: ClubContext, count: int) -> None:
    if db.scalar(select(RankAward.id).where(RankAward.club_id == ctx.club_id).limit(1)):
        return
    ranks = RankService(db, ctx).list()
    by_key = {(r.scale, r.code): r for r in ranks}
    rng = random.Random(7)
    today = date.today()
    athletes = db.scalars(
        select(Athlete).where(Athlete.club_id == ctx.club_id, Athlete.deleted_at.is_(None))
    ).all()
    for a in athletes:
        disc = {d.code: d for d in a.disciplines}
        start = max(a.joined_date or today - timedelta(days=900), today - timedelta(days=2500))
        bjj = disc.get("bjj_gi") or disc.get("bjj_nogi")
        if bjj is not None:
            kid = is_minor(a.birth_date, today)
            scale, belts = ("bjj_kids", KIDS_BELTS) if kid else ("bjj", ADULT_BELTS)
            on = start
            for code in belts[: rng.randint(1, len(belts))]:
                rank = by_key.get((scale, code))
                if rank is None or on > today:
                    break
                for stripe in range(rng.randint(0, 4) + 1):
                    if on > today:
                        break
                    db.add(
                        RankAward(
                            club_id=ctx.club_id,
                            athlete_id=a.id,
                            rank_id=rank.id,
                            discipline_id=bjj.id,
                            stripes=stripe,
                            awarded_on=on,
                            awarded_by=rng.choice(DEMO_COACHES),
                        )
                    )
                    on += timedelta(days=rng.randint(90, 200))
        for code in ("grappling", "pankration", "mma"):
            d = disc.get(code)
            if d is None or rng.random() < 0.4:
                continue
            on = start + timedelta(days=rng.randint(60, 400))
            for rc in SPORT_RANKS[: rng.randint(1, 3)]:
                rank = by_key.get(("sport", rc))
                if rank is None or on > today:
                    break
                db.add(
                    RankAward(
                        club_id=ctx.club_id,
                        athlete_id=a.id,
                        rank_id=rank.id,
                        discipline_id=d.id,
                        stripes=0,
                        awarded_on=on,
                        certificate_no=f"DEMO-{rng.randint(100, 999)}",
                    )
                )
                on += timedelta(days=rng.randint(200, 400))
        if rng.random() < 0.15:
            db.add(
                Title(
                    club_id=ctx.club_id,
                    athlete_id=a.id,
                    kind=TitleKind.TITLE.value,
                    name=rng.choice(DEMO_TITLES),
                    awarded_on=today - timedelta(days=rng.randint(10, 600)),
                    issuer="Демо-федерація",
                )
            )
    db.flush()
