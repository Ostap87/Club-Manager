"""Head line of the restrictions block on the athlete profile (spec 2.8)."""

from collections.abc import Mapping
from typing import Any

from sqlalchemy.orm import Session

from app.core.context import ClubContext
from app.core.i18n import Translator
from app.modules.athletes.extensions import BlockStatus, BlockSummary
from app.modules.athletes.models import Athlete
from app.modules.athletes.records import fmt_date, pending_count
from app.modules.restrictions.router import profile_context
from app.modules.restrictions.service import LEVEL_COLOR, LEVELS

TONE = {"amber": "warning", "rose": "danger"}


def context(session: Session, ctx: ClubContext, athlete: Athlete) -> dict[str, Any]:
    """The section's context, open while a restriction is active, with its pending count."""
    out = profile_context(session, ctx, athlete)
    ids = [r.id for r in [*out["active"], *out["past"]]]
    out["block_open"] = bool(out["active"])
    out["pending"] = pending_count(session, ctx, "restriction", athlete, ids)
    return out


def summary(ctx: Mapping[str, Any], t: Translator) -> BlockSummary:
    active = ctx.get("active") or []
    pending = int(ctx.get("pending", 0))
    if not active:
        return BlockSummary(t.gettext("restrictions.summary.none"), pending=pending)
    # The most severe one: the later in LEVELS.
    r = max(active, key=lambda x: LEVELS.index(x.level) if x.level in LEVELS else -1)
    level = t.gettext(f"restrictions.level.{r.level}")
    text = level
    if r.until is not None:
        text = t.gettext("restrictions.flag.until", level=level, date=fmt_date(r.until))
    status = BlockStatus(level, TONE.get(LEVEL_COLOR.get(r.level, "amber"), "warning"))
    return BlockSummary(text, status, pending, attention=True)
