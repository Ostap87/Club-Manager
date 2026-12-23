"""Demo groups: children, juniors and adults of the first member clubs, with a weekly
schedule and the athletes sorted into them by age."""

from __future__ import annotations

from datetime import timedelta

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.context import ClubContext
from app.modules.athletes.domain import age_on
from app.modules.athletes.models import (
    Athlete,
    AthleteStatus,
    Discipline,
    MemberClub,
    member_club_coach,
)
from app.modules.groups.models import (
    TrainingGroup,
    TrainingGroupMember,
    TrainingPlan,
    TrainingSessionChange,
    TrainingSlot,
)
from app.modules.groups.sessions import CANCELLED

# name, colour, ages (from, to), has a discipline, weekdays, start, end
DEMO = (
    ("Діти 6–10", "amber", (0, 10), False, (1, 3, 5), "17:00", "18:00"),
    ("Юніори 11–15", "sky", (11, 15), True, (1, 3, 5), "18:15", "19:30"),
    ("Дорослі", "indigo", (16, 200), True, (2, 4), "19:00", "20:30"),
)
SATURDAY = (6, "11:00", "12:30")  # one more training of the adults
CANCEL_REASON = "Зал зайнято змаганнями"
# What each group works on this week: a theme and the details.
PLANS = (
    (
        "Страховки та перекати",
        "Розминка з іграми.\nСтраховка назад і на бік.\nБоротьба за хват у парах.",
    ),
    (
        "Проходи в ноги",
        "Вхід в одну ногу з різних стійок.\nЗахист: спрол.\nСпаринги із завданням: 3 х 3 хв.",
    ),
    (
        "Проходи гарду",
        "Пн/Вт: торреадор і перехід у бічний контроль.\n"
        "Ср/Чт: прохід на колінах, захист від трикутника.\n"
        "Сб: позиційні спаринги з гарду.",
    ),
)
PLACES = ("Зал 1", "Зал 2")


def seed(db: Session, ctx: ClubContext, count: int) -> None:
    if db.scalar(select(TrainingGroup.id).where(TrainingGroup.club_id == ctx.club_id).limit(1)):
        return
    clubs = db.scalars(
        select(MemberClub)
        .where(
            MemberClub.club_id == ctx.club_id,
            MemberClub.deleted_at.is_(None),
            MemberClub.is_active.is_(True),
        )
        .order_by(MemberClub.sort_order, MemberClub.name)
        .limit(2)
    ).all()
    discipline = db.scalar(
        select(Discipline)
        .where(
            Discipline.club_id == ctx.club_id,
            Discipline.deleted_at.is_(None),
            Discipline.is_active.is_(True),
        )
        .order_by(Discipline.sort_order, Discipline.name)
        .limit(1)
    )
    today = ctx.today()
    since = today - timedelta(days=today.isoweekday() - 1 + 28)  # a Monday four weeks ago
    for club in clubs:
        coach = db.scalar(
            select(member_club_coach.c.user_id)
            .where(member_club_coach.c.member_club_id == club.id)
            .limit(1)
        )
        athletes = db.scalars(
            select(Athlete).where(
                Athlete.club_id == ctx.club_id,
                Athlete.deleted_at.is_(None),
                Athlete.status == AthleteStatus.ACTIVE.value,
                Athlete.member_club_id == club.id,
            )
        ).all()
        for i, (name, color, (low, high), with_discipline, days, start, end) in enumerate(DEMO):
            group = TrainingGroup(
                club_id=ctx.club_id,
                member_club_id=club.id,
                name=name,
                color=color,
                discipline_id=discipline.id if with_discipline and discipline else None,
                # A group needs a coach: the member club's, else whoever seeds (an admin).
                coach_user_id=coach or ctx.actor.user_id,
            )
            db.add(group)
            db.flush()
            theme, content = PLANS[i % len(PLANS)]
            db.add(
                TrainingPlan(
                    club_id=ctx.club_id,
                    group_id=group.id,
                    week_start=today - timedelta(days=today.isoweekday() - 1),
                    theme=theme,
                    content=content,
                )
            )
            slots = [(d, start, end) for d in days]
            if i == len(DEMO) - 1:
                slots.append(SATURDAY)
            for weekday, starts_at, ends_at in slots:
                slot = TrainingSlot(
                    club_id=ctx.club_id,
                    group_id=group.id,
                    weekday=weekday,
                    starts_at=starts_at,
                    ends_at=ends_at,
                    place=PLACES[i % len(PLACES)],
                    started_on=since,
                )
                db.add(slot)
            if i == 0:
                # One training of the next week is cancelled, to see how it looks.
                db.flush()
                db.add(
                    TrainingSessionChange(
                        club_id=ctx.club_id,
                        group_id=group.id,
                        slot_id=slot.id,
                        held_on=since + timedelta(days=5 * 7 + slot.weekday - 1),
                        kind=CANCELLED,
                        reason=CANCEL_REASON,
                    )
                )
            for a in athletes:
                if low <= age_on(a.birth_date, today) <= high:
                    db.add(
                        TrainingGroupMember(
                            club_id=ctx.club_id,
                            group_id=group.id,
                            athlete_id=a.id,
                            joined_on=since,
                        )
                    )
