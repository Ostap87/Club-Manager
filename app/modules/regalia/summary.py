"""Head lines of the level and achievements profile blocks (built from their own context)."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from app.core.i18n import Translator
from app.modules.athletes.extensions import BlockSummary


def level_summary(ctx: Mapping[str, Any], t: Translator) -> BlockSummary | None:
    """Current levels joined by " · ": a belt with its stripes, a sport rank."""
    current = ctx.get("current") or []
    if not current:
        return BlockSummary(text=t.gettext("regalia.empty"))
    parts = []
    for c in current:
        text = c.rank.name
        if c.is_belt and c.stripes:
            text += ", " + t.ngettext("regalia.stripes_n", c.stripes)
        parts.append(text)
    return BlockSummary(text=" · ".join(parts))


def achievements_summary(ctx: Mapping[str, Any], t: Translator) -> BlockSummary | None:
    """The number of achievements and the latest one by date."""
    titles = ctx.get("titles") or []
    if not titles:
        return BlockSummary(text=t.gettext("regalia.titles_empty"))
    text = t.ngettext("regalia.summary.achievements", len(titles))
    dated = [x for x in titles if x.awarded_on]
    if dated:
        last = max(dated, key=lambda x: (x.awarded_on, x.created_at))
        text += " · " + t.gettext("regalia.summary.last", name=last.name)
    return BlockSummary(text=text)
