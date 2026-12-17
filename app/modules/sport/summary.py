"""Head line of the federations profile block (built from the block's own context)."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from sqlalchemy.orm import Session

from app.core.context import ClubContext
from app.core.i18n import Translator
from app.modules.athletes.extensions import BlockSummary
from app.modules.athletes.models import Athlete
from app.modules.athletes.records import pending_count
from app.modules.sport.router import profile_context

MAX_NAMES = 3


def federations_context(session: Session, ctx: ClubContext, athlete: Athlete) -> dict[str, Any]:
    """The block's context with the number of proposals waiting for approval."""
    out = profile_context(session, ctx, athlete)
    ids = [m.id for m, _state in out["memberships"]]
    out["pending"] = pending_count(session, ctx, "federation_membership", athlete, ids)
    return out


def federations_summary(ctx: Mapping[str, Any], t: Translator) -> BlockSummary | None:
    """Short names of the current season's federations and the fee state. Without a
    membership for the current season, the latest season stands in."""
    rows = ctx.get("memberships") or []
    pending = int(ctx.get("pending", 0))
    if not rows:
        return BlockSummary(text=t.gettext("sport.empty"), pending=pending)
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
            text=f"{text} · {t.ngettext('sport.summary.unpaid', unpaid)}",
            pending=pending,
            attention=True,
        )
    return BlockSummary(text=f"{text} · {t.gettext('sport.summary.paid')}", pending=pending)
