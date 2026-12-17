"""Head line of the coaches block on the athlete profile (spec 2.8)."""

from collections.abc import Mapping
from typing import Any

from app.core.i18n import Translator
from app.modules.athletes.extensions import BlockSummary


def _names(names: list[str], limit: int = 3) -> str:
    """At most ``limit`` names, then "+N"."""
    shown = ", ".join(names[:limit])
    return f"{shown} +{len(names) - limit}" if len(names) > limit else shown


def summary(ctx: Mapping[str, Any], t: Translator) -> BlockSummary:
    names = [c.user.display_name for c in ctx.get("cards") or []]
    if not names:
        return BlockSummary(t.gettext("profiles.athlete_section.empty"))
    return BlockSummary(_names(names))
