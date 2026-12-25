"""Report extension: current belts, stripes, sport ranks and titles."""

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
from app.modules.athletes.queries import scoped
from app.modules.athletes.reports import DATASET
from app.modules.regalia.grading import awards_by_athlete
from app.modules.regalia.models import RankAward, Title
from app.modules.regalia.service import REGALIA, CurrentRank, current_ranks
from app.modules.sport.service import SCALES, RankService

GROUP = "regalia.report.group"
KEY = "regalia.current"
TITLES = "regalia.titles"


def _prepare(session: Session, ctx: ClubContext, rows: Sequence[Any]) -> Mapping[str, Any]:
    ids = [a.id for a in rows]
    current = {k: current_ranks(v) for k, v in awards_by_athlete(session, ctx, ids).items()}
    titles: dict[str, list[Title]] = {}
    for i in range(0, len(ids), 500):
        for x in session.scalars(
            select(Title)
            .where(
                Title.club_id == ctx.club_id,
                Title.deleted_at.is_(None),
                Title.athlete_id.in_(ids[i : i + 500]),
            )
            .order_by(Title.awarded_on.desc().nulls_last())
        ):
            titles.setdefault(x.athlete_id, []).append(x)
    return {KEY: current, TITLES: titles}


def _current(a: Athlete, rc: RunContext) -> list[CurrentRank]:
    return rc.data.get(KEY, {}).get(a.id, [])


def _belt(a: Athlete, rc: RunContext) -> list[Chip]:
    return [
        Chip(c.rank.label + (f" ({c.stripes})" if c.stripes else ""), c.rank.color)
        for c in _current(a, rc)
        if c.is_belt
    ]


def _belt_since(a: Athlete, rc: RunContext) -> Any:
    return next((c.since for c in _current(a, rc) if c.is_belt), None)


def _stripes(a: Athlete, rc: RunContext) -> Any:
    return next((c.stripes for c in _current(a, rc) if c.is_belt), None)


def _stripe_since(a: Athlete, rc: RunContext) -> Any:
    return next((c.stripe_since for c in _current(a, rc) if c.is_belt), None)


def _sport_ranks(a: Athlete, rc: RunContext) -> list[Chip]:
    out = []
    for c in _current(a, rc):
        if c.is_belt:
            continue
        disc = c.award.discipline.name if c.award.discipline else ""
        out.append(Chip(f"{disc}: {c.rank.label}" if disc else c.rank.label, c.rank.color))
    return out


def _titles(a: Athlete, rc: RunContext) -> str:
    return "; ".join(x.name for x in rc.data.get(TITLES, {}).get(a.id, []))


def _rank_options(session: Session, ctx: ClubContext, t: Translator) -> list[tuple[str, str]]:
    out = []
    for r in RankService(session, ctx).list():
        scale = t.gettext(f"sport.scale.{r.scale}") if r.scale in SCALES else r.scale
        out.append((r.id, f"{r.name} · {scale}"))
    return out


def _held_options(session: Session, ctx: ClubContext, t: Translator) -> list[tuple[str, str]]:
    """The belts and ranks that athletes the viewer sees were given."""
    held = set(
        session.scalars(
            scoped(
                select(RankAward.rank_id)
                .join(Athlete, Athlete.id == RankAward.athlete_id)
                .where(
                    RankAward.club_id == ctx.club_id,
                    RankAward.deleted_at.is_(None),
                    Athlete.deleted_at.is_(None),
                ),
                ctx,
            ).distinct()
        )
    )
    return [o for o in _rank_options(session, ctx, t) if o[0] in held] if held else []


def _has_rank(stmt: Select[Any], value: Any, rc: RunContext) -> Select[Any]:
    """Athletes whose *current* rank (latest award in its group) is one of the values."""
    wanted = set(value)
    ids = [
        athlete_id
        for athlete_id, awards in awards_by_athlete(rc.session, rc.ctx, None).items()
        if any(c.rank.id in wanted for c in current_ranks(awards))
    ]
    return stmt.where(Athlete.id.in_(ids))


def _min_stripes(stmt: Select[Any], value: Any, rc: RunContext) -> Select[Any]:
    try:
        n = int(value)
    except (TypeError, ValueError):
        return stmt
    ids = [
        athlete_id
        for athlete_id, awards in awards_by_athlete(rc.session, rc.ctx, None).items()
        if any(c.is_belt and c.stripes == n for c in current_ranks(awards))
    ]
    return stmt.where(Athlete.id.in_(ids))


def _stripe_options(_s: Session, _c: ClubContext, _t: Translator) -> list[tuple[str, str]]:
    return [(str(n), str(n)) for n in range(5)]


EXTENSION = DatasetExtension(
    dataset=DATASET.key,
    filters=[
        ReportFilter(
            "rank",
            "regalia.report.rank",
            "multi",
            REGALIA,
            _has_rank,
            _rank_options,
            GROUP,
            order=10,
            list_filter=True,
            section="training",
            list_options=_held_options,
        ),
        ReportFilter(
            "stripes",
            "regalia.field.stripes",
            "choice",
            REGALIA,
            _min_stripes,
            _stripe_options,
            GROUP,
            order=20,
        ),
    ],
    columns=[
        ReportColumn("belt", "regalia.report.belt", REGALIA, _belt, "chips", order=200),
        ReportColumn("belt_stripes", "regalia.field.stripes", REGALIA, _stripes, "number", 201),
        ReportColumn("belt_since", "regalia.report.belt_since", REGALIA, _belt_since, "date", 202),
        ReportColumn(
            "stripe_since", "regalia.report.stripe_since", REGALIA, _stripe_since, "date", 203
        ),
        ReportColumn(
            "sport_ranks", "regalia.report.sport_ranks", REGALIA, _sport_ranks, "chips", 204
        ),
        ReportColumn("titles", "regalia.titles", REGALIA, _titles, order=205),
    ],
    prepare=_prepare,
)


KINDS = [
    ReportKind(
        "belts",
        "regalia.report.kind.belts",
        "regalia.report.kind.belts.about",
        columns=("name", "belt", "belt_stripes", "belt_since", "sport_ranks", "titles"),
        filters=("rank", "stripes", "club"),
        needs=("belt",),
        preset={"status": ["active", "paused"]},
        icon="star",
        order=70,
    )
]
