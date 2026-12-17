"""Head line of the medical certificate block on the athlete profile (spec 2.8)."""

from collections.abc import Mapping
from typing import Any

from app.core.i18n import Translator
from app.modules.athletes.extensions import BlockStatus, BlockSummary
from app.modules.athletes.records import fmt_date


def summary(ctx: Mapping[str, Any], t: Translator) -> BlockSummary:
    status = str(ctx["status"])
    tone = str(ctx["badge"]).removeprefix("badge-")
    badge = BlockStatus(t.gettext(f"medical.status.{status}"), tone)
    cert = ctx.get("cert")
    if cert is None:
        return BlockSummary(t.gettext("medical.profile.none"), badge)
    return BlockSummary(t.gettext("medical.valid_until", date=fmt_date(cert.valid_until)), badge)
