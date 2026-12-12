"""Demo data: one upcoming trip (roster, staff, travel plan) and one finished trip.

Built on the demo tournaments of the competitions module; names are fictional."""

from __future__ import annotations

import random
from datetime import date, datetime, time, timedelta

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.context import ClubContext
from app.modules.athletes.domain import age_on
from app.modules.athletes.models import Athlete
from app.modules.competitions.models import Registration, Tournament
from app.modules.teams.models import (
    LegKind,
    MemberRole,
    MemberStatus,
    StaffRole,
    Team,
    TeamLeg,
    TeamMember,
    TeamStaff,
    TeamStatus,
    Transport,
)


def _age_category(athlete: Athlete, day: date) -> str:
    age = age_on(athlete.birth_date, day)
    return "Діти" if age < 12 else "Юніори" if age < 18 else "Дорослі"


def seed(db: Session, ctx: ClubContext, count: int) -> None:
    if db.scalar(select(Team.id).where(Team.club_id == ctx.club_id).limit(1)):
        return
    tournaments = list(
        db.scalars(
            select(Tournament)
            .where(Tournament.club_id == ctx.club_id, Tournament.deleted_at.is_(None))
            .order_by(Tournament.starts_on)
        )
    )
    today = datetime.now().date()
    upcoming = next((t for t in tournaments if t.starts_on > today), None)
    past = next((t for t in reversed(tournaments) if t.starts_on < today), None)
    athletes = list(
        db.scalars(
            select(Athlete)
            .where(
                Athlete.club_id == ctx.club_id,
                Athlete.deleted_at.is_(None),
                Athlete.status == "active",
            )
            .order_by(Athlete.sort_name)
        )
    )
    if upcoming is None or len(athletes) < 4:
        return
    rng = random.Random(42)
    owner = next((a.member_club_id for a in athletes if a.member_club_id), None)
    if owner:
        athletes = [a for a in athletes if a.member_club_id == owner] or athletes

    team = Team(
        club_id=ctx.club_id,
        name=f"Команда на «{upcoming.name}»",
        tournament_id=upcoming.id,
        member_club_id=owner,
        starts_on=upcoming.starts_on - timedelta(days=1),
        ends_on=upcoming.ends_on or upcoming.starts_on,
        destination=upcoming.location,
        status=TeamStatus.CONFIRMED.value,
        notes="Демо-виїзд: зібратися за 15 хвилин до відправлення.",
    )
    db.add(team)
    db.flush()
    regs = {
        r.athlete_id: r
        for r in db.scalars(select(Registration).where(Registration.tournament_id == upcoming.id))
    }
    picked = [a for a in athletes if a.id in regs][:8]
    for a in athletes:
        if len(picked) >= 7:
            break
        if a not in picked:
            picked.append(a)
    members = []
    for i, a in enumerate(picked):
        reg = regs.get(a.id)
        m = TeamMember(
            club_id=ctx.club_id,
            team_id=team.id,
            athlete_id=a.id,
            role=MemberRole.RESERVE.value if i == len(picked) - 1 else MemberRole.ATHLETE.value,
            status=rng.choice([MemberStatus.CONFIRMED.value] * 3 + [MemberStatus.INVITED.value]),
            discipline_id=reg.discipline_id if reg else None,
            weight_class=reg.weight_class if reg else None,
            age_category=_age_category(a, upcoming.starts_on),
            travels=True,
            needs_accommodation=i % 3 != 0,
        )
        db.add(m)
        members.append(m)
    db.add_all(
        [
            TeamStaff(
                club_id=ctx.club_id,
                team_id=team.id,
                name="Демо Тренер",
                role=StaffRole.HEAD_COACH.value,
                phone="+380000000001",
            ),
            TeamStaff(
                club_id=ctx.club_id,
                team_id=team.id,
                name="Демо Водій",
                role=StaffRole.DRIVER.value,
                phone="+380000000002",
            ),
        ]
    )
    day0 = team.starts_on or upcoming.starts_on
    plan = [
        (LegKind.DEPARTURE, "Збір і виїзд", "Демоград, спортзал", time(7, 0), Transport.BUS),
        (
            LegKind.ACCOMMODATION,
            "Заселення",
            f"{upcoming.location}, демо-готель",
            time(14, 0),
            Transport.NONE,
        ),
        (
            LegKind.WEIGH_IN,
            "Зважування",
            f"{upcoming.location}, спорткомплекс",
            time(17, 30),
            Transport.NONE,
        ),
        (LegKind.RETURN, "Повернення", "Демоград", time(19, 0), Transport.BUS),
    ]
    for order, (kind, title, place, at, transport) in enumerate(plan, 1):
        day = day0 if kind != LegKind.RETURN else (team.ends_on or day0)
        db.add(
            TeamLeg(
                club_id=ctx.club_id,
                team_id=team.id,
                kind=kind.value,
                title=title,
                place=place,
                starts_at=datetime.combine(day, at),
                transport=transport.value,
                sort_order=order,
            )
        )

    if past is not None:
        old = Team(
            club_id=ctx.club_id,
            name=f"Команда на «{past.name}»",
            tournament_id=past.id,
            member_club_id=owner,
            starts_on=past.starts_on,
            ends_on=past.ends_on or past.starts_on,
            destination=past.location,
            status=TeamStatus.FINISHED.value,
        )
        db.add(old)
        db.flush()
        for a in rng.sample(athletes, k=min(len(athletes), 4)):
            db.add(
                TeamMember(
                    club_id=ctx.club_id,
                    team_id=old.id,
                    athlete_id=a.id,
                    status=MemberStatus.CONFIRMED.value,
                )
            )
    db.flush()
