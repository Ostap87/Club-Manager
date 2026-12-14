"""What the insurance module puts into the administrator's trash (``app/core/trash.py``)."""

from __future__ import annotations

from sqlalchemy.orm import Session

from app.core.trash import TrashKind, day, join
from app.modules.athletes.models import Athlete
from app.modules.athletes.trash import athlete_name
from app.modules.insurance.models import InsurancePolicy


def _policy(session: Session, p: InsurancePolicy) -> str:
    return join(
        athlete_name(session, p.athlete_id), p.provider, p.policy_number, day(p.valid_until)
    )


KINDS = [
    TrashKind(
        "insurance_policy",
        InsurancePolicy,
        "insurance.trash.policy",
        _policy,
        parents=(("athlete_id", Athlete),),
        order=60,
    ),
]
