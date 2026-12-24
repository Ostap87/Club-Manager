"""Report extension: insurance status column and filter for the athletes dataset."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from datetime import timedelta
from typing import Any

from sqlalchemy import Select, or_, select
from sqlalchemy.orm import Session

from app.core.context import ClubContext
from app.core.i18n import Translator
from app.core.reports import (
    Chip,
    DatasetExtension,
    ReportColumn,
    ReportFilter,
    ReportKind,
    RunContext,
)
from app.modules.athletes.models import Athlete
from app.modules.athletes.reports import DATASET
from app.modules.insurance.models import InsurancePolicy
from app.modules.insurance.service import (
    EXPIRING_DAYS,
    INSURANCE,
    InsuranceStatus,
    athlete_status,
    policies_by_athlete,
)

GROUP = "insurance.report.group"
KEY = "insurance.status"
COLORS = {
    InsuranceStatus.VALID: "emerald",
    InsuranceStatus.EXPIRING: "amber",
    InsuranceStatus.EXPIRED: "rose",
    InsuranceStatus.UPCOMING: "sky",
    InsuranceStatus.NONE: "muted",
}


def _prepare(session: Session, ctx: ClubContext, rows: Sequence[Any]) -> Mapping[str, Any]:
    today = ctx.today()
    policies = policies_by_athlete(session, ctx, [a.id for a in rows])
    return {KEY: {a.id: athlete_status(policies.get(a.id, []), today) for a in rows}}


def _status(a: Athlete, rc: RunContext) -> list[Chip]:
    status, _p = rc.data.get(KEY, {}).get(a.id, (InsuranceStatus.NONE, None))
    return [Chip(rc.t.gettext(f"insurance.status.{status.value}"), COLORS[status])]


def _until(a: Athlete, rc: RunContext) -> str:
    _s, policy = rc.data.get(KEY, {}).get(a.id, (InsuranceStatus.NONE, None))
    return policy.valid_until.strftime("%d.%m.%Y") if policy else ""


def _provider(a: Athlete, rc: RunContext) -> str:
    _s, policy = rc.data.get(KEY, {}).get(a.id, (InsuranceStatus.NONE, None))
    if policy is None:
        return ""
    return " · ".join(x for x in (policy.provider, policy.policy_number or "") if x)


def _options(_s: Session, _c: ClubContext, t: Translator) -> list[tuple[str, str]]:
    return [
        ("insured", t.gettext("insurance.filter.insured")),
        ("expiring", t.gettext("insurance.filter.expiring")),
        ("uninsured", t.gettext("insurance.filter.uninsured")),
    ]


def _list_options(s: Session, c: ClubContext, t: Translator) -> list[tuple[str, str]]:
    """Nothing to choose while the club keeps no policies."""
    any_kept = s.scalar(
        select(InsurancePolicy.id)
        .where(InsurancePolicy.club_id == c.club_id, InsurancePolicy.deleted_at.is_(None))
        .limit(1)
    )
    return _options(s, c, t) if any_kept else []


def _filter(stmt: Select[Any], value: Any, rc: RunContext) -> Select[Any]:
    today = rc.today
    covering = select(InsurancePolicy.athlete_id).where(
        InsurancePolicy.club_id == rc.ctx.club_id,
        InsurancePolicy.deleted_at.is_(None),
        InsurancePolicy.tournament_id.is_(None),
        InsurancePolicy.valid_until >= today,
        or_(InsurancePolicy.valid_from.is_(None), InsurancePolicy.valid_from <= today),
    )
    if value == "insured":
        return stmt.where(Athlete.id.in_(covering))
    if value == "uninsured":
        return stmt.where(Athlete.id.not_in(covering))
    if value == "expiring":
        horizon = today + timedelta(days=EXPIRING_DAYS)
        long_term = covering.where(InsurancePolicy.valid_until > horizon)
        return stmt.where(Athlete.id.in_(covering), Athlete.id.not_in(long_term))
    return stmt


EXTENSION = DatasetExtension(
    dataset=DATASET.key,
    filters=[
        ReportFilter(
            "insurance",
            "insurance.report.status",
            "choice",
            INSURANCE,
            _filter,
            _options,
            GROUP,
            10,
            list_filter=True,
            section="papers",
            list_options=_list_options,
        ),
    ],
    columns=[
        ReportColumn(
            "insurance_status", "insurance.report.status", INSURANCE, _status, "chips", 400
        ),
        ReportColumn("insurance_until", "insurance.report.until", INSURANCE, _until, order=401),
        ReportColumn(
            "insurance_policy", "insurance.report.policy", INSURANCE, _provider, order=402
        ),
    ],
    prepare=_prepare,
)


KINDS = [
    ReportKind(
        "insurance",
        "insurance.report.kind.insurance",
        "insurance.report.kind.insurance.about",
        columns=("name", "insurance_status", "insurance_until", "insurance_policy", "phone"),
        filters=("insurance", "club"),
        needs=("insurance",),
        preset={"status": ["active", "paused"]},
        sort="insurance_until",
        icon="shield",
        order=55,
    )
]
