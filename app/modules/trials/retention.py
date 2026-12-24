"""Old trials that did not become a membership, for the page of personal data past its
period (``app.core.retention``). What the person typed into the form goes with the trial;
the card of the athlete stays and has its own period. A trial that is still ahead, or not
past its period yet, keeps the card: somebody who left has come back."""

from __future__ import annotations

from collections.abc import Sequence
from datetime import date

from sqlalchemy import func, or_, select
from sqlalchemy.orm import Session

from app.core.clock import club_today
from app.core.context import ClubContext
from app.core.retention import (
    RetentionKeep,
    RetentionKind,
    RetentionRow,
    kind_months,
    months_before,
)
from app.modules.athletes.models import Athlete
from app.modules.trials.models import Trial, TrialStatus
from app.modules.trials.service import TrialService

# The later of the first contact and the day of the trial counts.
planned = func.coalesce(Trial.trial_date, Trial.first_contact_on)


def _old(session: Session, ctx: ClubContext, before: date) -> list[RetentionRow]:
    rows = session.execute(
        select(Trial, Athlete)
        .join(Athlete, Athlete.id == Trial.athlete_id)
        .where(
            Trial.club_id == ctx.club_id,
            Trial.deleted_at.is_(None),
            Athlete.deleted_at.is_(None),
            # A trial that became a membership is part of the club's figures.
            Trial.status != TrialStatus.CONVERTED.value,
            Trial.first_contact_on < before,
            planned < before,
        )
    )
    out = [
        RetentionRow(t.id, a.full_name, max(t.first_contact_on, t.trial_date or t.first_contact_on))
        for t, a in rows
    ]
    return sorted(out, key=lambda r: (r.since, r.id))


def _remove(session: Session, ctx: ClubContext, trial_id: str) -> None:
    svc = TrialService(session, ctx)
    svc.delete(svc.repo.get(trial_id))


def with_trials(session: Session, club_id: str, ids: Sequence[str]) -> Sequence[str]:
    """Who has a trial that nobody has finished with, or one newer than the period."""
    before = months_before(club_today(session, club_id), kind_months(session, club_id, KINDS[0]))
    return session.scalars(
        select(Trial.athlete_id)
        .where(
            Trial.club_id == club_id,
            Trial.deleted_at.is_(None),
            Trial.athlete_id.in_(ids),
            or_(
                Trial.status.in_((TrialStatus.REQUESTED.value, TrialStatus.SCHEDULED.value)),
                Trial.first_contact_on >= before,
                planned >= before,
            ),
        )
        .distinct()
    ).all()


KINDS = [
    RetentionKind(
        "trial", "trials.retention.label", "trials.retention.hint", 12, _old, _remove, order=40
    )
]

# About the card's period only: a card deleted by hand goes for good with its trials.
KEEP = [RetentionKeep("trials.retention.keep", with_trials, for_good=False)]
