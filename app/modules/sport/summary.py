"""Head line of the federations profile block (built from the block's own context)."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from app.core.i18n import Translator
from app.modules.athletes.extensions import BlockSummary

MAX_NAMES = 3


def federations_summary(ctx: Mapping[str, Any], t: Translator) -> BlockSummary | None:
    """Short names of the current season's federations and the fee state. Without a
    membership for the current season, the latest season stands in."""
    rows = ctx.get("memberships") or []
    if not rows:
        return BlockSummary(text=t.gettext("sport.empty"))
    seasons = {m.season for m, _state in rows}
    season = ctx.get("season")
    if season not in seasons:
        season = max(seasons)
    current = [(m, state) for m, state in rows if m.season == season]
    names: list[str] = []
    for m, _state in current:
        if m.federation.short_name not in names:
            names.append(m.federation.short_name)
    text = ", ".join(names[:MAX_NAMES])
    if len(names) > MAX_NAMES:
        text += " " + t.gettext("common.more_n", n=len(names) - MAX_NAMES)
    unpaid = sum(1 for _m, state in current if state == "unpaid")
    if unpaid:
        return BlockSummary(
            text=f"{text} · {t.ngettext('sport.summary.unpaid', unpaid)}", attention=True
        )
    return BlockSummary(text=f"{text} · {t.gettext('sport.summary.paid')}")
