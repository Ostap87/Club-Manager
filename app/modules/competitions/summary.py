"""The two competition blocks of the athlete profile (spec 2.8): registrations and
results. Both show the data of ``router.profile_context``."""

from collections.abc import Mapping
from typing import Any

from sqlalchemy.orm import Session

from app.core.context import ClubContext
from app.core.i18n import Translator
from app.modules.athletes.extensions import BlockSummary
from app.modules.athletes.models import Athlete
from app.modules.athletes.records import fmt_date, pending_count
from app.modules.competitions.models import RegistrationStatus
from app.modules.competitions.router import profile_context

_SHARED = "competitions.profile"


def _shared(session: Session, ctx: ClubContext, athlete: Athlete) -> dict[str, Any]:
    """The profile context, built once for both blocks of one page: the first block
    builds and keeps it, the second takes it."""
    key = (_SHARED, athlete.id)
    cached = session.info.pop(key, None)
    if cached is not None:
        return dict(cached)
    out = profile_context(session, ctx, athlete)
    session.info[key] = out
    return dict(out)


def registrations_context(session: Session, ctx: ClubContext, athlete: Athlete) -> dict[str, Any]:
    out = _shared(session, ctx, athlete)
    ids = [r.id for r in out["registrations"]]
    out["pending"] = pending_count(session, ctx, "tournament_registration", athlete, ids)
    return out


def results_context(session: Session, ctx: ClubContext, athlete: Athlete) -> dict[str, Any]:
    out = _shared(session, ctx, athlete)
    ids = [r.id for r in out["results"]]
    out["pending"] = pending_count(session, ctx, "competition_result", athlete, ids)
    return out


def registrations_summary(ctx: Mapping[str, Any], t: Translator) -> BlockSummary:
    pending = int(ctx.get("pending", 0))
    regs = [
        r
        for r in ctx.get("registrations") or []
        if r.status != RegistrationStatus.WITHDRAWN.value and r.tournament.deleted_at is None
    ]
    if not regs:
        return BlockSummary(t.gettext("competitions.summary.no_upcoming"), pending=pending)
    first = regs[0].tournament
    text = " ? ".join(
        (
            t.ngettext("competitions.summary.upcoming", len(regs)),
            t.gettext("competitions.summary.next", name=first.name, date=fmt_date(first.starts_on)),
        )
    )
    return BlockSummary(text, pending=pending)


def results_summary(ctx: Mapping[str, Any], t: Translator) -> BlockSummary:
    pending = int(ctx.get("pending", 0))
    n = len(ctx.get("results") or [])
    if not n:
        return BlockSummary(t.gettext("competitions.summary.no_results"), pending=pending)
    return BlockSummary(t.ngettext("competitions.summary.results", n), pending=pending)
