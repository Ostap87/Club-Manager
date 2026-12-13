"""Competitions block of the athlete progress history: medals and results over time."""

from __future__ import annotations

from typing import Any

from sqlalchemy.orm import Session

from app.core.context import ClubContext
from app.modules.athletes.extensions import ProgressBlock
from app.modules.athletes.models import Athlete
from app.modules.competitions.service import (
    RESULTS,
    TOURNAMENT,
    medals_by_year,
    result_service,
    summarize,
)


def progress_context(session: Session, ctx: ClubContext, athlete: Athlete) -> dict[str, Any]:
    svc = result_service(session, ctx)
    results = svc.for_athlete(athlete)
    return {
        "results": results,
        "summary": summarize(results),
        "years": medals_by_year(results),
        "show_tournament_links": svc.perms.can_read(TOURNAMENT),
        "empty": not results,
    }


PROGRESS_BLOCK = ProgressBlock(
    key="achievements",
    label_key="competitions.progress.title",
    template="competitions/_progress.html",
    empty_key="competitions.empty",
    resource=RESULTS,
    context=progress_context,
    icon="trophy",
    order=30,
)
