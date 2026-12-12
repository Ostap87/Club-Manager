"""Demo attendance: three months of fake training sessions for the seeded athletes."""

from __future__ import annotations

import random
from datetime import date, time, timedelta

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.context import ClubContext
from app.modules.athletes.models import Athlete, AthleteStatus, MemberClub
from app.modules.attendance.models import AttendanceMark, AttendanceSession, MarkStatus

TRAINING_DAYS = (0, 2, 4)  # Mon, Wed, Fri
DAYS_BACK = 91


def seed(db: Session, ctx: ClubContext, count: int) -> None:
    rng = random.Random()  # noqa: S311 - demo data
    today = date.today()
    clubs = list(
        db.scalars(
            select(MemberClub).where(
                MemberClub.club_id == ctx.club_id, MemberClub.deleted_at.is_(None)
            )
        )
    )
    athletes = list(
        db.scalars(
            select(Athlete).where(
                Athlete.club_id == ctx.club_id,
                Athlete.deleted_at.is_(None),
                Athlete.status == AthleteStatus.ACTIVE.value,
                Athlete.member_club_id.is_not(None),
            )
        )
    )
    # Some athletes stopped coming a while ago: they feed "absent > 30 days".
    dropped = {a.id for a in athletes if rng.random() < 0.15}
    reliability = {a.id: rng.uniform(0.55, 0.95) for a in athletes}
    for club in clubs:
        members = [a for a in athletes if a.member_club_id == club.id]
        if not members:
            continue
        disciplines = {d.id: d for a in members for d in a.disciplines}
        for back in range(DAYS_BACK, -1, -1):
            day = today - timedelta(days=back)
            if day.weekday() not in TRAINING_DAYS or not disciplines:
                continue
            discipline = rng.choice(list(disciplines.values()))
            s = AttendanceSession(
                club_id=ctx.club_id,
                member_club_id=club.id,
                held_on=day,
                discipline_id=discipline.id,
                start_time=time(rng.choice([17, 18, 19]), 0),
                coach_user_id=ctx.actor.user_id,
            )
            db.add(s)
            for a in members:
                if discipline not in a.disciplines:
                    continue
                if a.id in dropped and back < 40:
                    status = MarkStatus.ABSENT
                else:
                    roll = rng.random()
                    if roll < reliability[a.id]:
                        status = MarkStatus.PRESENT
                    elif roll < reliability[a.id] + 0.06:
                        status = MarkStatus.EXCUSED
                    else:
                        status = MarkStatus.ABSENT
                s.marks.append(
                    AttendanceMark(club_id=ctx.club_id, athlete_id=a.id, status=status.value)
                )
    db.flush()
