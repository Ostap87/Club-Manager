"""Regalia block of the athlete progress history: the rank ladder per scale and titles."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date
from typing import Any

from sqlalchemy.orm import Session

from app.core.context import ClubContext
from app.modules.athletes.extensions import ProgressBlock
from app.modules.athletes.models import Athlete
from app.modules.regalia.models import RankAward
from app.modules.regalia.service import REGALIA, award_service, is_belt, title_service
from app.modules.sport.service import SCALES


@dataclass(frozen=True)
class LadderStep:
    award: RankAward
    belt: bool
    months: int | None  # months since the previous step on the same scale


@dataclass(frozen=True)
class Ladder:
    scale: str
    steps: list[LadderStep]  # newest first


def months_between(start: date, end: date) -> int:
    months = (end.year - start.year) * 12 + end.month - start.month
    if end.day < start.day:
        months -= 1
    return max(months, 0)


def ladders(awards: list[RankAward]) -> list[Ladder]:
    """Group awards by rank scale, oldest first, and count months between promotions."""
    by_scale: dict[str, list[RankAward]] = {}
    for a in sorted(awards, key=lambda x: (x.awarded_on, x.created_at)):
        by_scale.setdefault(a.rank.scale, []).append(a)
    order = {s: i for i, s in enumerate(SCALES)}
    out = []
    for scale in sorted(by_scale, key=lambda s: (order.get(s, len(order)), s)):
        items = by_scale[scale]
        steps = [
            LadderStep(
                a,
                is_belt(a.rank),
                months_between(items[i - 1].awarded_on, a.awarded_on) if i else None,
            )
            for i, a in enumerate(items)
        ]
        out.append(Ladder(scale, list(reversed(steps))))
    return out


def progress_context(session: Session, ctx: ClubContext, athlete: Athlete) -> dict[str, Any]:
    awards = award_service(session, ctx).for_athlete(athlete)
    titles = title_service(session, ctx).for_athlete(athlete)
    return {
        "ladders": ladders(awards),
        "titles": titles,
        "known_scales": SCALES,
        "empty": not awards and not titles,
    }


PROGRESS_BLOCK = ProgressBlock(
    key="ranks",
    label_key="regalia.progress.title",
    template="regalia/_progress.html",
    empty_key="regalia.progress.empty",
    resource=REGALIA,
    context=progress_context,
    icon="star",
    order=20,
)
