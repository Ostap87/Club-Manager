"""Head line of the attendance block on the athlete profile (spec 2.8)."""

from collections.abc import Mapping
from typing import Any

from app.core.i18n import Translator
from app.modules.athletes.extensions import BlockSummary
from app.modules.athletes.records import fmt_date


def summary(ctx: Mapping[str, Any], t: Translator) -> BlockSummary:
    st = ctx["stats"]
    if not st.total and st.last_visit is None:
        return BlockSummary(t.gettext("attendance.profile.empty"))
    return BlockSummary(
        t.gettext(
            "attendance.summary",
            n=st.present,
            pct="?" if st.pct is None else st.pct,
            date=fmt_date(st.last_visit) or "?",
        )
    )
