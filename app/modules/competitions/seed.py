"""Demo data: fictional tournaments, registrations and results."""

from __future__ import annotations

import random
from datetime import date, timedelta

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.context import ClubContext
from app.modules.athletes.models import Athlete
from app.modules.competitions.models import (
    Registration,
    RegistrationStatus,
    Result,
    Tournament,
    TournamentLevel,
)

# (name, days from today, level); names are clearly fictional.
DEMO_TOURNAMENTS = (
    ("Демо-кубок осені", -420, TournamentLevel.REGIONAL),
    ("Відкритий демо-турнір", -300, TournamentLevel.NATIONAL),
    ("Зимовий демо-чемпіонат", -160, TournamentLevel.NATIONAL),
    ("Клубна демо-першість", -45, TournamentLevel.CLUB),
    ("Весняний демо-кубок", 21, TournamentLevel.REGIONAL),
    ("Міжнародний демо-open", 75, TournamentLevel.INTERNATIONAL),
)
DEMO_CITIES = ("Демоград", "Тестопіль", "Прикладне")
WEIGHTS = ("-57", "-64", "-70", "-76", "-82", "-88", "-94", "+94")
LIMITS = (57, 64, 70, 76, 82, 88, 94)


def _class_index(a: Athlete) -> int | None:
    """Index in WEIGHTS of the class the athlete's weight fits (None: never weighed)."""
    if a.current_weight_kg is None:
        return None
    return next((i for i, kg in enumerate(LIMITS) if a.current_weight_kg <= kg), len(LIMITS))


def seed(db: Session, ctx: ClubContext, count: int) -> None:
    if db.scalar(select(Tournament.id).where(Tournament.club_id == ctx.club_id).limit(1)):
        return
    rng = random.Random(11)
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
    for name, offset, level in DEMO_TOURNAMENTS:
        starts = today + timedelta(days=offset)
        t = Tournament(
            club_id=ctx.club_id,
            name=name,
            starts_on=starts,
            ends_on=starts + timedelta(days=1) if level != TournamentLevel.CLUB else None,
            location=rng.choice(DEMO_CITIES),
            organizer="Демо-федерація",
            level=level.value,
            registration_deadline=starts - timedelta(days=7),
        )
        db.add(t)
        db.flush()
        team = rng.sample(athletes, k=min(len(athletes), rng.randint(4, 9)))
        # Two of an upcoming team are entered a class below their weight, so the weight
        # control card has something to show.
        can_cut = [a.id for a in team if 0 < (_class_index(a) or 0) < len(LIMITS)]
        cut = set(can_cut[:2]) if offset > 0 else set()
        for a in team:
            disc = rng.choice(a.disciplines) if a.disciplines else None
            index = _class_index(a)
            weight = rng.choice(WEIGHTS) if index is None else WEIGHTS[index - (a.id in cut)]
            if offset > 0:
                db.add(
                    Registration(
                        club_id=ctx.club_id,
                        athlete_id=a.id,
                        tournament_id=t.id,
                        discipline_id=disc.id if disc else None,
                        weight_class=weight,
                        status=rng.choice(
                            [
                                RegistrationStatus.REGISTERED.value,
                                RegistrationStatus.CONFIRMED.value,
                            ]
                        ),
                    )
                )
                continue
            fights = rng.randint(1, 4)
            wins = rng.randint(0, fights)
            place = rng.choice((0, 0, 1, 2, 3, 3)) if wins else 0
            sub = rng.randint(0, wins)
            ko = rng.randint(0, wins - sub) if disc is not None and disc.code == "mma" else 0
            db.add(
                Result(
                    club_id=ctx.club_id,
                    athlete_id=a.id,
                    tournament_id=t.id,
                    event_name=t.name,
                    event_date=t.starts_on,
                    location=t.location,
                    discipline_id=disc.id if disc else None,
                    weight_class=weight,
                    place=place,
                    fights=fights,
                    wins=wins,
                    losses=fights - wins,
                    wins_submission=sub,
                    wins_ko=ko,
                    wins_points=wins - sub - ko,
                )
            )
    db.flush()
