"""Old trials that did not become a membership, for the page of personal data past its
period (``app.core.retention``). What the person typed into the form goes with the trial;
the card of the athlete stays and has its own period."""

from __future__ import annotations

from datetime import date

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.core.context import ClubContext
from app.core.retention import RetentionKind, RetentionRow
from app.modules.athletes.models import Athlete
from app.modules.trials.models import Trial, TrialStatus
from app.modules.trials.service import TrialService


def _old(session: Session, ctx: ClubContext, before: date) -> list[RetentionRow]:
    # The later of the first contact and the day of the trial.
    planned = func.coalesce(Trial.trial_date, Trial.first_contact_on)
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


KINDS = [
    RetentionKind(
        "trial", "trials.retention.label", "trials.retention.hint", 12, _old, _remove, order=40
    )
]
