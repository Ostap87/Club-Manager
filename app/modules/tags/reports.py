"""The tags in the athletes report and in the filters of the athlete list."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import Any

from sqlalchemy import Select, select
from sqlalchemy.orm import Session

from app.core.context import ClubContext
from app.core.i18n import Translator
from app.core.reports import DatasetExtension, ReportColumn, ReportFilter, RunContext
from app.modules.athletes.models import Athlete
from app.modules.tags.models import Tag, TagLink
from app.modules.tags.service import TAG, tag_service


def _options(session: Session, ctx: ClubContext, _t: Translator) -> list[tuple[str, str]]:
    return [(t.id, t.name) for t in tag_service(session, ctx).tags()]


def _filter(stmt: Select[Any], value: Any, rc: RunContext) -> Select[Any]:
    """Athletes with any of the chosen tags."""
    ids = [str(v) for v in value] if isinstance(value, list | tuple) else [str(value)]
    marked = (
        select(TagLink.athlete_id)
        .join(Tag, Tag.id == TagLink.tag_id)
        .where(TagLink.club_id == rc.ctx.club_id, TagLink.tag_id.in_(ids), Tag.deleted_at.is_(None))
    )
    return stmt.where(Athlete.id.in_(marked))


def _prepare(session: Session, ctx: ClubContext, rows: Sequence[Any]) -> Mapping[str, Any]:
    return {"tags": tag_service(session, ctx).of_athletes([a.id for a in rows]) if rows else {}}


def _names(a: Athlete, rc: RunContext) -> str | None:
    return ", ".join(t.name for t in rc.data.get("tags", {}).get(a.id, [])) or None


EXTENSION = DatasetExtension(
    dataset="athletes",
    filters=[
        ReportFilter(
            "tags",
            "tags.title",
            "multi",
            TAG,
            _filter,
            options=_options,
            order=95,
            list_filter=True,
            section="person",
        )
    ],
    columns=[ReportColumn("tags", "tags.title", TAG, _names, order=95)],
    prepare=_prepare,
)
