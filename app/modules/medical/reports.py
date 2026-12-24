"""Columns and a filter that medical adds to the athletes report dataset."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from datetime import date
from typing import Any

from sqlalchemy import Select, select
from sqlalchemy.orm import Session

from app.core.context import ClubContext
from app.core.i18n import Translator
from app.core.reports import DatasetExtension, ReportColumn, ReportFilter, ReportKind, RunContext
from app.modules.athletes.models import Athlete
from app.modules.medical import domain
from app.modules.medical.domain import STATUSES, Status
from app.modules.medical.models import MedicalCertificate
from app.modules.medical.service import MEDICAL

GROUP = "medical.report.group"


def _current(session: Session, club_id: str) -> dict[str, MedicalCertificate]:
    rows = session.scalars(
        select(MedicalCertificate).where(
            MedicalCertificate.club_id == club_id, MedicalCertificate.deleted_at.is_(None)
        )
    ).all()
    return domain.current_by_athlete(rows)


def _options(_s: Session, _c: ClubContext, t: Translator) -> list[tuple[str, str]]:
    return [(s, t.gettext(f"medical.status.{s}")) for s in STATUSES]


def _list_options(s: Session, c: ClubContext, t: Translator) -> list[tuple[str, str]]:
    """Nothing to choose while the club keeps no certificates."""
    any_kept = s.scalar(
        select(MedicalCertificate.id)
        .where(MedicalCertificate.club_id == c.club_id, MedicalCertificate.deleted_at.is_(None))
        .limit(1)
    )
    return _options(s, c, t) if any_kept else []


def _filter(stmt: Select[Any], value: Any, rc: RunContext) -> Select[Any]:
    if value not in STATUSES:
        return stmt
    current = _current(rc.session, rc.ctx.club_id)
    if value == Status.MISSING:
        return stmt.where(Athlete.id.not_in(list(current)))
    ids = [a for a, c in current.items() if domain.status(c, rc.today) == value]
    return stmt.where(Athlete.id.in_(ids))


def _prepare(session: Session, ctx: ClubContext, rows: Sequence[Any]) -> Mapping[str, Any]:
    return {"medical": _current(session, ctx.club_id) if rows else {}}


def _cert(a: Athlete, rc: RunContext) -> MedicalCertificate | None:
    c: MedicalCertificate | None = rc.data.get("medical", {}).get(a.id)
    return c


def _status(a: Athlete, rc: RunContext) -> str:
    return rc.t.gettext(f"medical.status.{domain.status(_cert(a, rc), rc.today)}")


def _until(a: Athlete, rc: RunContext) -> date | None:
    c = _cert(a, rc)
    return c.valid_until if c else None


EXTENSION = DatasetExtension(
    dataset="athletes",
    filters=[
        ReportFilter(
            "medical_status",
            "medical.report.status",
            "choice",
            MEDICAL,
            _filter,
            _options,
            GROUP,
            order=400,
            list_filter=True,
            section="papers",
            list_options=_list_options,
        )
    ],
    columns=[
        ReportColumn("medical_status", "medical.report.status", MEDICAL, _status, order=400),
        ReportColumn(
            "medical_valid_until",
            "medical.report.valid_until",
            MEDICAL,
            _until,
            kind="date",
            order=401,
        ),
    ],
    prepare=_prepare,
)


KINDS = [
    ReportKind(
        "medical",
        "medical.report.kind.medical",
        "medical.report.kind.medical.about",
        columns=("name", "medical_status", "medical_valid_until", "phone", "club"),
        filters=("medical_status", "club"),
        needs=("medical_status",),
        preset={"status": ["active", "paused"]},
        sort="medical_valid_until",
        icon="heart",
        order=50,
    )
]
