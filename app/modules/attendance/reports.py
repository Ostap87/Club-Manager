"""Columns and a filter that attendance adds to the athletes report dataset."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from datetime import date, timedelta
from typing import Any

from sqlalchemy import Select
from sqlalchemy.orm import Session

from app.core.context import ClubContext
from app.core.i18n import Translator
from app.core.reports import DatasetExtension, ReportColumn, ReportFilter, ReportKind, RunContext
from app.modules.athletes.models import Athlete
from app.modules.athletes.queries import somebody_has
from app.modules.attendance.models import AttendanceMark
from app.modules.attendance.service import ATTENDANCE, attended_since, present_since

GROUP = "attendance.report.group"
NO_VISITS_DAYS = (7, 14, 30, 60, 90)


def _no_visit_options(_s: Session, _c: ClubContext, t: Translator) -> list[tuple[str, str]]:
    return [(str(n), t.gettext("attendance.report.no_visits_for", days=n)) for n in NO_VISITS_DAYS]


def _list_options(s: Session, c: ClubContext, t: Translator) -> list[tuple[str, str]]:
    """Nothing to choose while no visits are marked: everybody would be "not seen"."""
    return _no_visit_options(s, c, t) if somebody_has(s, c, AttendanceMark) else []


def _no_visits(stmt: Select[Any], value: Any, rc: RunContext) -> Select[Any]:
    try:
        days = int(value)
    except (TypeError, ValueError):
        return stmt
    if days not in NO_VISITS_DAYS:
        return stmt
    since = rc.today - timedelta(days=days)
    return stmt.where(Athlete.id.not_in(attended_since(rc.ctx.club_id, since)))


def _prepare(session: Session, ctx: ClubContext, rows: Sequence[Any]) -> Mapping[str, Any]:
    if not rows:
        return {"attendance": {}}
    since = ctx.today() - timedelta(days=30)
    recent = {aid: int(n) for aid, n, _last in session.execute(present_since(ctx.club_id, since))}
    ever = {aid: last for aid, _n, last in session.execute(present_since(ctx.club_id, date.min))}
    return {"attendance": {"visits_30": recent, "last": ever}}


def _visits(a: Athlete, rc: RunContext) -> int:
    return int(rc.data.get("attendance", {}).get("visits_30", {}).get(a.id, 0))


def _last(a: Athlete, rc: RunContext) -> Any:
    return rc.data.get("attendance", {}).get("last", {}).get(a.id)


EXTENSION = DatasetExtension(
    dataset="athletes",
    filters=[
        ReportFilter(
            "attendance_no_visits",
            "attendance.report.no_visits",
            "choice",
            ATTENDANCE,
            _no_visits,
            _no_visit_options,
            GROUP,
            order=200,
            list_filter=True,
            section="training",
            list_options=_list_options,
        )
    ],
    columns=[
        ReportColumn(
            "attendance_visits_30",
            "attendance.report.visits_30",
            ATTENDANCE,
            _visits,
            kind="number",
            order=200,
        ),
        ReportColumn(
            "attendance_last_visit",
            "attendance.report.last_visit",
            ATTENDANCE,
            _last,
            kind="date",
            order=201,
        ),
    ],
    prepare=_prepare,
)


KINDS = [
    ReportKind(
        "absent",
        "attendance.report.kind.absent",
        "attendance.report.kind.absent.about",
        columns=("name", "attendance_last_visit", "phone", "parents_phone", "club"),
        filters=("attendance_no_visits", "club"),
        needs=("attendance_no_visits",),
        preset={"attendance_no_visits": "14", "status": ["active"]},
        sort="attendance_last_visit",
        icon="calendar",
        order=30,
    )
]
