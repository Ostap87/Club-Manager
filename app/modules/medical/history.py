"""What the medical certificates tell in the athlete's history (``athlete.timeline``): that one
was added and that it ran out. Nothing of what is written in it."""

from __future__ import annotations

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.context import ClubContext
from app.core.i18n import Translator
from app.modules.athletes.extensions import TimelineEntry, day_of
from app.modules.athletes.models import Athlete
from app.modules.medical.models import MedicalCertificate


def entries(
    session: Session, ctx: ClubContext, athlete: Athlete, t: Translator
) -> list[TimelineEntry]:
    out = []
    for x in session.scalars(
        select(MedicalCertificate)
        .where(
            MedicalCertificate.club_id == ctx.club_id,
            MedicalCertificate.athlete_id == athlete.id,
            MedicalCertificate.deleted_at.is_(None),
        )
        .order_by(MedicalCertificate.valid_until.desc(), MedicalCertificate.id.desc())
    ):
        if x.valid_until < ctx.today():
            text = t.gettext("medical.history.ended")
            out.append(TimelineEntry(x.valid_until, "document_end", text))
        text = t.gettext("medical.history.added", date=f"{x.valid_until:%d.%m.%Y}")
        out.append(TimelineEntry(day_of(ctx, x.created_at), "document", text))
    return out
