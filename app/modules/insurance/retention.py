"""Expired insurance policies past their period (``app.core.retention``). The last general
one of an athlete who has not left stays: without it the reminder that a new one is needed
would be gone too. A policy bought for one tournament reminds of nothing."""

from __future__ import annotations

from datetime import date

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.context import ClubContext
from app.core.rbac.service import PermissionService
from app.core.retention import RetentionKind, RetentionRow
from app.modules.athletes.models import Athlete, AthleteStatus
from app.modules.insurance.models import InsurancePolicy
from app.modules.insurance.service import InsuranceService, athlete_status, policies_by_athlete


def _expired(session: Session, ctx: ClubContext, before: date) -> list[RetentionRow]:
    rows = session.execute(
        select(InsurancePolicy, Athlete)
        .join(Athlete, Athlete.id == InsurancePolicy.athlete_id)
        .where(
            InsurancePolicy.club_id == ctx.club_id,
            InsurancePolicy.deleted_at.is_(None),
            # Of a deleted athlete: it goes and comes back with the card.
            Athlete.deleted_at.is_(None),
            InsurancePolicy.valid_until < before,
        )
        .order_by(InsurancePolicy.valid_until, InsurancePolicy.id)
    )
    found = [(r, a) for r, a in rows]
    staying = list({a.id for _r, a in found if a.status != AthleteStatus.LEFT.value})
    today = ctx.today()
    current: set[str] = set()  # the policies that count
    for policies in policies_by_athlete(session, ctx, staying).values():
        _status, policy = athlete_status(policies, today)
        if policy is not None:
            current.add(policy.id)
    return [
        RetentionRow(
            r.id,
            a.full_name,
            r.valid_until,
            kept_key="insurance.retention.keep" if r.id in current else "",
        )
        for r, a in found
    ]


def _remove(session: Session, ctx: ClubContext, record_id: str) -> None:
    svc = InsuranceService(session, ctx, PermissionService(session, ctx.actor))
    svc.delete(svc.get(record_id))


KINDS = [
    RetentionKind(
        "insurance_policy",
        "insurance.retention.label",
        "insurance.retention.hint",
        24,
        _expired,
        _remove,
        order=30,
    )
]
