"""Head lines of the level and achievements profile blocks (built from their own context)."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from sqlalchemy.orm import Session

from app.core.context import ClubContext
from app.core.i18n import Translator
from app.modules.athletes.extensions import BlockSummary
from app.modules.athletes.models import Athlete
from app.modules.athletes.records import pending_count
from app.modules.regalia.router import achievements_context, profile_context


def level_context(session: Session, ctx: ClubContext, athlete: Athlete) -> dict[str, Any]:
    """The level block's context with the number of proposals waiting for approval."""
    out = profile_context(session, ctx, athlete)
    ids = [a.id for a in out["awards"]]
    out["pending"] = pending_count(session, ctx, "rank_award", athlete, ids)
    return out


def titles_context(session: Session, ctx: ClubContext, athlete: Athlete) -> dict[str, Any]:
    """The achievements block's context with the number of proposals waiting."""
    out = achievements_context(session, ctx, athlete)
    ids = [x.id for x in out["titles"]]
    out["pending"] = pending_count(session, ctx, "athlete_title", athlete, ids)
    return out


def level_summary(ctx: Mapping[str, Any], t: Translator) -> BlockSummary | None:
    """Current levels joined by " · ": a belt with its stripes, a sport rank."""
    current = ctx.get("current") or []
    pending = int(ctx.get("pending", 0))
    if not current:
        return BlockSummary(text=t.gettext("regalia.empty"), pending=pending)
    parts = []
    for c in current:
        text = c.rank.name
        if c.is_belt and c.stripes:
            text += ", " + t.ngettext("regalia.stripes_n", c.stripes)
        parts.append(text)
    return BlockSummary(text=" · ".join(parts), pending=pending)


def achievements_summary(ctx: Mapping[str, Any], t: Translator) -> BlockSummary | None:
    """The number of achievements and the latest one by date."""
    titles = ctx.get("titles") or []
    pending = int(ctx.get("pending", 0))
    if not titles:
        return BlockSummary(text=t.gettext("regalia.titles_empty"), pending=pending)
    text = t.ngettext("regalia.summary.achievements", len(titles))
    dated = [x for x in titles if x.awarded_on]
    if dated:
        last = max(dated, key=lambda x: (x.awarded_on, x.created_at))
        text += " · " + t.gettext("regalia.summary.last", name=last.name)
    return BlockSummary(text=text, pending=pending)
