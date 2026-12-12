"""Demo medical certificates (fake data, no scans): a mix of valid, expiring, expired
and missing certificates, some athletes with an older certificate in history."""

from __future__ import annotations

import random
from datetime import date, timedelta

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.context import ClubContext
from app.modules.athletes.models import Athlete, AthleteStatus
from app.modules.medical.models import MedicalCertificate

ISSUERS = (
    "Лікарсько-фізкультурний диспансер (демо)",
    "Спортивна поліклініка «Демо»",
    "Медичний центр «Приклад»",
)


def seed(db: Session, ctx: ClubContext, count: int) -> None:
    rng = random.Random()  # noqa: S311 - demo data
    today = date.today()
    athletes = db.scalars(
        select(Athlete).where(
            Athlete.club_id == ctx.club_id,
            Athlete.deleted_at.is_(None),
            Athlete.status != AthleteStatus.LEFT.value,
        )
    ).all()
    for a in athletes:
        scenario = rng.choices(["valid", "expiring", "expired", "missing"], [58, 16, 16, 10])[0]
        if scenario == "missing":
            continue
        if scenario == "valid":
            until = today + timedelta(days=rng.randint(31, 330))
        elif scenario == "expiring":
            until = today + timedelta(days=rng.randint(0, 30))
        else:
            until = today - timedelta(days=rng.randint(1, 120))
        issued = until - timedelta(days=rng.choice((182, 365)))
        issued = min(issued, today)
        if rng.random() < 0.4:  # an older certificate in the history
            db.add(
                MedicalCertificate(
                    club_id=ctx.club_id,
                    athlete_id=a.id,
                    issued_on=issued - timedelta(days=365),
                    valid_until=issued - timedelta(days=1),
                    issuer=rng.choice(ISSUERS),
                )
            )
        db.add(
            MedicalCertificate(
                club_id=ctx.club_id,
                athlete_id=a.id,
                issued_on=issued,
                valid_until=until,
                issuer=rng.choice(ISSUERS),
                note="Допуск без обмежень" if rng.random() < 0.3 else None,
            )
        )
    db.flush()
