"""Report extension: tournament registrations and competition results."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import Any

from sqlalchemy import Select, select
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
from app.modules.competitions.models import Registration, RegistrationStatus, Result
from app.modules.competitions.service import RESULTS, MedalSummary, TournamentService, summarize

GROUP = "competitions.report.group"
KEY = "competitions.results"


def _prepare(session: Session, ctx: ClubContext, rows: Sequence[Any]) -> Mapping[str, Any]:
    ids = [a.id for a in rows]
    by_athlete: dict[str, list[Result]] = {}
    for i in range(0, len(ids), 500):
        for r in session.scalars(
            select(Result)
            .where(
                Result.club_id == ctx.club_id,
                Result.deleted_at.is_(None),
                Result.athlete_id.in_(ids[i : i + 500]),
            )
            .order_by(Result.event_date.desc())
        ):
            by_athlete.setdefault(r.athlete_id, []).append(r)
    return {KEY: by_athlete}


def _results(a: Athlete, rc: RunContext) -> list[Result]:
    return rc.data.get(KEY, {}).get(a.id, [])


def _summary(a: Athlete, rc: RunContext) -> MedalSummary:
    return summarize(_results(a, rc))


def _medals(a: Athlete, rc: RunContext) -> list[Chip]:
    s = _summary(a, rc)
    out = []
    for n, color, place in ((s.gold, "amber", 1), (s.silver, "slate", 2), (s.bronze, "orange", 3)):
        if n:
            label = rc.t.gettext(f"competitions.place_short.{place}")
            out.append(Chip(f"{label} \u00d7 {n}", color))
    return out


def _count(a: Athlete, rc: RunContext) -> int:
    return len(_results(a, rc))


def _record(a: Athlete, rc: RunContext) -> str:
    s = _summary(a, rc)
    return f"{s.wins}\u2013{s.losses}" if s.fights else ""


def _last(a: Athlete, rc: RunContext) -> str:
    rs = _results(a, rc)
    if not rs:
        return ""
    r = rs[0]
    place = rc.t.gettext(f"competitions.place.{r.place}")
    return f"{r.event_name} ({r.event_date.strftime('%d.%m.%Y')}) — {place}"


def _tournament_options(
    session: Session, ctx: ClubContext, _t: Translator
) -> list[tuple[str, str]]:
    return [
        (t.id, f"{t.name} · {t.starts_on.strftime('%d.%m.%Y')}")
        for t in TournamentService(session, ctx).list()
    ]


def _registered(stmt: Select[Any], value: Any, rc: RunContext) -> Select[Any]:
    ids = select(Registration.athlete_id).where(
        Registration.club_id == rc.ctx.club_id,
        Registration.deleted_at.is_(None),
        Registration.status != RegistrationStatus.WITHDRAWN.value,
        Registration.tournament_id.in_(list(value)),
    )
    return stmt.where(Athlete.id.in_(ids))


def _medal_options(_s: Session, _c: ClubContext, t: Translator) -> list[tuple[str, str]]:
    return [
        ("medal", t.gettext("competitions.filter.any_medal")),
        ("1", t.gettext("competitions.place.1")),
        ("none", t.gettext("competitions.filter.no_results")),
    ]


def _medalists(stmt: Select[Any], value: Any, rc: RunContext) -> Select[Any]:
    base = select(Result.athlete_id).where(
        Result.club_id == rc.ctx.club_id, Result.deleted_at.is_(None)
    )
    if value == "medal":
        return stmt.where(Athlete.id.in_(base.where(Result.place.in_((1, 2, 3)))))
    if value == "1":
        return stmt.where(Athlete.id.in_(base.where(Result.place == 1)))
    if value == "none":
        return stmt.where(Athlete.id.not_in(base))
    return stmt


EXTENSION = DatasetExtension(
    dataset=DATASET.key,
    filters=[
        ReportFilter(
            "tournament",
            "competitions.report.tournament",
            "multi",
            RESULTS,
            _registered,
            _tournament_options,
            GROUP,
            order=10,
        ),
        ReportFilter(
            "medals",
            "competitions.report.medals",
            "choice",
            RESULTS,
            _medalists,
            _medal_options,
            GROUP,
            order=20,
        ),
    ],
    columns=[
        ReportColumn("medals", "competitions.report.medals", RESULTS, _medals, "chips", order=300),
        ReportColumn("results_count", "competitions.report.count", RESULTS, _count, "number", 301),
        ReportColumn("fight_record", "competitions.report.record", RESULTS, _record, order=302),
        ReportColumn("last_result", "competitions.report.last", RESULTS, _last, order=303),
    ],
    prepare=_prepare,
)


KINDS = [
    ReportKind(
        "medals",
        "competitions.report.kind.medals",
        "competitions.report.kind.medals.about",
        columns=("name", "medals", "results_count", "fight_record", "last_result"),
        filters=("medals", "tournament", "club"),
        needs=("medals",),
        icon="trophy",
        order=80,
    )
]
