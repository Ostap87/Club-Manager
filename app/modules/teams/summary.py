"""Head line of the teams block on the athlete profile (spec 2.8)."""

from collections.abc import Mapping
from typing import Any

from app.core.i18n import Translator
from app.modules.athletes.extensions import BlockSummary


def summary(ctx: Mapping[str, Any], t: Translator) -> BlockSummary:
    n = len(ctx.get("teams") or [])
    if not n:
        return BlockSummary(t.gettext("teams.profile.empty"))
    return BlockSummary(t.ngettext("teams.summary.count", n))
