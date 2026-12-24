"""Head line of the membership block on the athlete profile (spec 2.8)."""

from collections.abc import Mapping
from typing import Any

from app.core.i18n import Translator
from app.modules.athletes.extensions import BlockStatus, BlockSummary
from app.modules.athletes.records import fmt_date
from app.modules.membership.service import status_text


def summary(ctx: Mapping[str, Any], t: Translator) -> BlockSummary:
    m = ctx.get("m")
    if m is None:
        return BlockSummary(t.gettext("membership.profile.none"))
    text = t.gettext("membership.summary", plan=m.plan.name, date=fmt_date(ctx["fz"].end))
    usage = ctx.get("usage")
    if usage is not None and usage.counted:
        text += " · " + t.gettext("membership.portal.left", left=usage.left, total=usage.total)
    status = str(ctx["status"])
    tone = ctx["badge"].get(ctx["status"], "badge-muted").removeprefix("badge-")
    return BlockSummary(text, BlockStatus(status_text(t, status, m.start_date), tone))
