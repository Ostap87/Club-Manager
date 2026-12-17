"""Head line of the insurance block on the athlete profile (spec 2.8)."""

from collections.abc import Mapping
from typing import Any

from sqlalchemy.orm import Session

from app.core.context import ClubContext
from app.core.i18n import Translator
from app.modules.athletes.extensions import BlockStatus, BlockSummary
from app.modules.athletes.models import Athlete
from app.modules.athletes.records import fmt_date, pending_count
from app.modules.insurance.router import profile_context


def context(session: Session, ctx: ClubContext, athlete: Athlete) -> dict[str, Any]:
    """The section's context with the count of its pending proposals."""
    out = profile_context(session, ctx, athlete)
    ids = [p.id for p in out["policies"]]
    out["pending"] = pending_count(session, ctx, "insurance_policy", athlete, ids)
    return out


def summary(ctx: Mapping[str, Any], t: Translator) -> BlockSummary:
    status = str(ctx["status"])
    tone = ctx["badges"].get(status, "badge-muted").removeprefix("badge-")
    badge = BlockStatus(t.gettext(f"insurance.status.{status}"), tone)
    pending = int(ctx.get("pending", 0))
    p = ctx.get("current")
    if p is None:
        return BlockSummary(t.gettext("insurance.status.none"), badge, pending)
    if p.valid_from:
        period = t.gettext(
            "insurance.period", start=fmt_date(p.valid_from), end=fmt_date(p.valid_until)
        )
    else:
        period = t.gettext("insurance.until", date=fmt_date(p.valid_until))
    return BlockSummary(
        t.gettext("insurance.summary", provider=p.provider, period=period), badge, pending
    )
