"""Expired medical certificates past their period (``app.core.retention``)."""

from __future__ import annotations

from datetime import date

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.context import ClubContext
from app.core.rbac.service import PermissionService
from app.core.retention import RetentionKind, RetentionRow
from app.modules.athletes.models import Athlete
from app.modules.medical.models import MedicalCertificate
from app.modules.medical.service import MedicalService


def _expired(session: Session, ctx: ClubContext, before: date) -> list[RetentionRow]:
    rows = session.execute(
        select(MedicalCertificate, Athlete)
        .join(Athlete, Athlete.id == MedicalCertificate.athlete_id)
        .where(
            MedicalCertificate.club_id == ctx.club_id,
            MedicalCertificate.deleted_at.is_(None),
            # Of a deleted athlete: it goes and comes back with the card.
            Athlete.deleted_at.is_(None),
            MedicalCertificate.valid_until < before,
        )
        .order_by(MedicalCertificate.valid_until, MedicalCertificate.id)
    )
    return [RetentionRow(r.id, a.full_name, r.valid_until) for r, a in rows]


def _remove(session: Session, ctx: ClubContext, record_id: str) -> None:
    svc = MedicalService(session, ctx, PermissionService(session, ctx.actor))
    svc.delete(svc.get(record_id))


KINDS = [
    RetentionKind(
        "medical_certificate",
        "medical.retention.label",
        "medical.retention.hint",
        12,
        _expired,
        _remove,
        order=20,
    )
]
