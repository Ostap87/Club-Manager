"""What the trials module puts into the administrator's list of deleted records."""

from __future__ import annotations

from sqlalchemy.orm import Session

from app.core.purge import purge_kind
from app.core.trash import TrashKind, day, join
from app.modules.athletes.models import Athlete
from app.modules.athletes.trash import athlete_name
from app.modules.trials.models import Trial


def _trial(session: Session, t: Trial) -> str:
    return join(athlete_name(session, t.athlete_id), day(t.trial_date or t.first_contact_on))


KINDS = [
    TrashKind(
        "trial",
        Trial,
        "trials.trash.trial",
        _trial,
        parents=(("athlete_id", Athlete),),
        purge=purge_kind(),
        order=62,
    ),
]
