"""Head line of the attendance block on the athlete profile (spec 2.8)."""

from collections.abc import Mapping
from typing import Any

from app.core.i18n import Translator
from app.modules.athletes.extensions import BlockSummary
from app.modules.athletes.records import fmt_date

EMPTY = "attendance.picture.empty"


def summary(ctx: Mapping[str, Any], t: Translator) -> BlockSummary:
    p = ctx["picture"]
    f = p.figures
    if not f.counted and p.last_visit is None:
        return BlockSummary(
            t.gettext("attendance.picture.never" if not p.ever and not f.private else EMPTY)
        )
    return BlockSummary(
        t.gettext(
            "attendance.summary",
            n=f.attended,
            pct="?" if f.pct is None else f.pct,
            date=fmt_date(p.last_visit) or "?",
        )
    )
