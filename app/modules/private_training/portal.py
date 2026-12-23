"""The personal cabinet: the athlete's own private trainings. The coach's note, the other
athletes of the training and what it writes off are not shown here (the memberships have
their own card)."""

from __future__ import annotations

from datetime import date, datetime
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.i18n import Translator
from app.core.models import User
from app.modules.athletes.coach_contacts import family_contacts
from app.modules.athletes.coach_contacts import out as contact_out
from app.modules.athletes.extensions import PORTAL_TRAINING, PortalCard, PortalTraining
from app.modules.athletes.models import Athlete, Discipline
from app.modules.private_training.models import (
    PrivateTraining,
    PrivateTrainingAthlete,
    TrainingStatus,
)
from app.modules.private_training.service import STATUS_TONE

AHEAD, PAST = 10, 5


def _own(club_id: str, athlete: Athlete) -> Any:
    """The athlete's own private trainings with the coach's name and the discipline (a
    select)."""
    return (
        select(PrivateTraining, User.display_name, Discipline.name)
        .join(PrivateTrainingAthlete, PrivateTrainingAthlete.training_id == PrivateTraining.id)
        .outerjoin(User, (User.id == PrivateTraining.coach_user_id) & User.deleted_at.is_(None))
        .outerjoin(Discipline, Discipline.id == PrivateTraining.discipline_id)
        .where(
            PrivateTraining.club_id == club_id,
            PrivateTraining.deleted_at.is_(None),
            PrivateTrainingAthlete.athlete_id == athlete.id,
            PrivateTrainingAthlete.deleted_at.is_(None),
            PrivateTrainingAthlete.takes_part.is_(True),
        )
    )


def card(session: Session, club_id: str, athlete: Athlete, today: date) -> dict[str, Any] | None:
    """What is ahead from today on (a cancelled training too: people must see that it is
    off) and the last held ones."""
    base = _own(club_id, athlete)
    day, hour = PrivateTraining.held_on, PrivateTraining.starts_at
    held = PrivateTraining.status == TrainingStatus.HELD.value
    ahead = session.execute(
        base.where(day >= today, ~held).order_by(day, hour, PrivateTraining.id).limit(AHEAD)
    ).all()
    past = session.execute(
        base.where(held).order_by(day.desc(), hour.desc(), PrivateTraining.id).limit(PAST)
    ).all()
    if not ahead and not past:
        return None
    planned = TrainingStatus.PLANNED.value
    contacts = family_contacts(
        session, club_id, athlete, {t.coach_user_id for t, *_ in ahead if t.status == planned}
    )
    return {
        "blocks": [
            (
                key,
                [
                    {
                        "t": t,
                        "coach": coach,
                        "discipline": discipline,
                        "contact": contacts.get(t.coach_user_id or "")
                        if key == "ahead" and t.status == planned
                        else None,
                    }
                    for t, coach, discipline in rows
                ],
            )
            for key, rows in (("ahead", ahead), ("past", past))
            if rows
        ],
        "tones": STATUS_TONE,
        "today": today,
    }


def coming(
    session: Session, club_id: str, athlete: Athlete, now: datetime, t: Translator
) -> list[PortalTraining]:
    """``athlete.portal_training``: the private trainings that are not over yet."""
    today, clock = now.date(), f"{now:%H:%M}"
    day, hour = PrivateTraining.held_on, PrivateTraining.starts_at
    rows = session.execute(
        _own(club_id, athlete)
        .where(day >= today, PrivateTraining.status != TrainingStatus.HELD.value)
        .order_by(day, hour, PrivateTraining.id)
        .limit(AHEAD)
    ).all()
    contacts = family_contacts(session, club_id, athlete, {r[0].coach_user_id for r in rows})
    found = []
    for training, coach, _discipline in rows:
        # A training past midnight ends before it starts by the clock: not over yet.
        if training.held_on == today and training.starts_at < training.ends_at <= clock:
            continue
        off = training.status == TrainingStatus.CANCELLED.value
        found.append(
            PortalTraining(
                training.held_on,
                training.starts_at,
                training.ends_at,
                t.gettext("private_training.portal.one"),
                place=training.place or "",
                coach=coach or "",
                off=off,
                state=t.gettext("private_training.status.cancelled") if off else "",
                tone="danger" if off else "muted",
                contact=None if off else contacts.get(training.coach_user_id or ""),
            )
        )
    return found


def family_coaches(session: Session, club_id: str, today: date) -> set[str]:
    """``athlete.family_coaches``: the coaches of the private trainings ahead."""
    return set(
        session.scalars(
            select(PrivateTraining.coach_user_id).where(
                PrivateTraining.club_id == club_id,
                PrivateTraining.deleted_at.is_(None),
                PrivateTraining.held_on >= today,
                PrivateTraining.status == TrainingStatus.PLANNED.value,
                PrivateTraining.coach_user_id.is_not(None),
            )
        )
    )


def out(card: dict[str, Any]) -> dict[str, Any]:
    return {
        key: [
            {
                "date": row["t"].held_on.isoformat(),
                "starts_at": row["t"].starts_at,
                "duration_min": row["t"].duration_min,
                "status": row["t"].status,
                "coach": row["coach"],
                "coach_contact": contact_out(row["contact"]),
                "discipline": row["discipline"],
                "place": row["t"].place,
            }
            for row in rows
        ]
        for key, rows in card["blocks"]
    }


CARD = PortalCard(
    key="private_training",
    label_key="module.private_training",
    template="private_training/_portal.html",
    context=card,
    icon="user",
    order=12,
    section=PORTAL_TRAINING,
    out=out,
)
