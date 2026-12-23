"""Report extension: federation memberships and annual fees."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import Any

from sqlalchemy import Select, exists, select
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
from app.modules.sport.models import FederationMembership
from app.modules.sport.service import FEE_COLORS, MEMBERSHIP, FederationService, fee_state

GROUP = "sport.report.group"
KEY = "sport.memberships"


def _prepare(session: Session, ctx: ClubContext, rows: Sequence[Any]) -> Mapping[str, Any]:
    ids = [a.id for a in rows]
    by_athlete: dict[str, list[FederationMembership]] = {}
    for i in range(0, len(ids), 500):
        chunk = ids[i : i + 500]
        for m in session.scalars(
            select(FederationMembership)
            .where(
                FederationMembership.club_id == ctx.club_id,
                FederationMembership.deleted_at.is_(None),
                FederationMembership.athlete_id.in_(chunk),
            )
            .order_by(FederationMembership.season.desc())
        ):
            by_athlete.setdefault(m.athlete_id, []).append(m)
    return {KEY: by_athlete}


def _current(a: Athlete, rc: RunContext) -> list[FederationMembership]:
    """Latest membership per federation."""
    seen: dict[str, FederationMembership] = {}
    for m in rc.data.get(KEY, {}).get(a.id, []):
        seen.setdefault(m.federation_id, m)
    return list(seen.values())


def _federations(a: Athlete, rc: RunContext) -> list[Chip]:
    return [Chip(m.federation.short_name, "indigo") for m in _current(a, rc)]


def _fees(a: Athlete, rc: RunContext) -> list[Chip]:
    out = []
    for m in _current(a, rc):
        state = fee_state(m, rc.today)
        label = f"{m.federation.short_name} {m.season}: {rc.t.gettext('sport.fee.' + state)}"
        out.append(Chip(label, FEE_COLORS[state]))
    return out


def _numbers(a: Athlete, rc: RunContext) -> str:
    return ", ".join(
        f"{m.federation.short_name} {m.member_number}" for m in _current(a, rc) if m.member_number
    )


def _fed_options(session: Session, ctx: ClubContext, _t: Translator) -> list[tuple[str, str]]:
    return [(f.id, f.short_name) for f in FederationService(session, ctx).list()]


def _member_of(stmt: Select[Any], value: Any, _rc: RunContext) -> Select[Any]:
    return stmt.where(
        exists().where(
            FederationMembership.athlete_id == Athlete.id,
            FederationMembership.deleted_at.is_(None),
            FederationMembership.federation_id.in_(value),
        )
    )


def _fee_options(_s: Session, _c: ClubContext, t: Translator) -> list[tuple[str, str]]:
    return [
        ("unpaid", t.gettext("sport.report.fee_unpaid")),
        ("paid", t.gettext("sport.report.fee_paid")),
    ]


def _fee(stmt: Select[Any], value: Any, rc: RunContext) -> Select[Any]:
    paid = exists().where(
        FederationMembership.athlete_id == Athlete.id,
        FederationMembership.deleted_at.is_(None),
        FederationMembership.season == rc.today.year,
        FederationMembership.fee_paid.is_(True),
    )
    return stmt.where(paid if value == "paid" else ~paid)


EXTENSION = DatasetExtension(
    dataset=DATASET.key,
    filters=[
        ReportFilter(
            "federation",
            "sport.field.federation",
            "multi",
            MEMBERSHIP,
            _member_of,
            _fed_options,
            GROUP,
            order=10,
        ),
        ReportFilter(
            "fee", "sport.report.fee", "choice", MEMBERSHIP, _fee, _fee_options, GROUP, order=20
        ),
    ],
    columns=[
        ReportColumn(
            "federations", "sport.report.federations", MEMBERSHIP, _federations, "chips", order=300
        ),
        ReportColumn(
            "federation_numbers", "sport.field.member_number", MEMBERSHIP, _numbers, order=301
        ),
        ReportColumn("federation_fees", "sport.report.fee", MEMBERSHIP, _fees, "chips", order=302),
    ],
    prepare=_prepare,
)


KINDS = [
    ReportKind(
        "federations",
        "sport.report.kind.federations",
        "sport.report.kind.federations.about",
        columns=("name", "federations", "federation_numbers", "federation_fees", "club"),
        filters=("federation", "fee", "club"),
        needs=("federations",),
        preset={"status": ["active", "paused"]},
        icon="id-badge",
        order=90,
    )
]
