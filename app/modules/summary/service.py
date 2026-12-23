"""The monthly summary: which month, who may see it, and the list of its sections.

The page, the API and the letter all go through :class:`SummaryService`, so the access
rules are the same everywhere: the resource ``summary`` (read) for a coach, the
sections each check the viewer's own rights on top of it, and every figure is counted
from what the viewer may see (the tenant and the coach's member clubs).
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import UTC, date, datetime, time
from typing import Any
from zoneinfo import ZoneInfo

from sqlalchemy.orm import Session

from app.core import clock
from app.core.context import ClubContext
from app.core.models import Club
from app.core.modules.registry import ModuleAccess, registry
from app.core.rbac.service import PermissionService
from app.core.ui import module_hidden
from app.modules.summary.extensions import SUMMARY_SECTION, SectionData, SummarySection

MODULE = "summary"
SUMMARY = "summary"  # permission resource: summary.read
# How far back the month picker goes (the current month is the newest).
MONTHS_BACK = 24


class BadMonth(ValueError):
    """A month that is not ``YYYY-MM`` or is outside the months offered."""


# ---- months ------------------------------------------------------------------------------


def add_months(first: date, months: int) -> date:
    """The first day of the month ``months`` after (or before) the month of ``first``."""
    y, m = divmod(first.year * 12 + first.month - 1 + months, 12)
    return date(y, m + 1, 1)


def month_key(first: date) -> str:
    return f"{first.year:04d}-{first.month:02d}"


def default_month(today: date) -> date:
    """The previous full month: what the page shows and the letter of the 1st sends."""
    return add_months(today.replace(day=1), -1)


def offered_months(today: date) -> list[date]:
    """Newest first: the current month and the 24 before it. Never a month to come."""
    this = today.replace(day=1)
    return [add_months(this, -i) for i in range(MONTHS_BACK + 1)]


def parse_month(raw: str | None, today: date) -> date:
    """The first day of the month ``YYYY-MM``; empty: the previous full month. Raises
    :class:`BadMonth` for anything else and for a month the picker does not offer."""
    text = (raw or "").strip()
    if not text:
        return default_month(today)
    parts = text.split("-")
    if len(parts) != 2 or len(parts[0]) != 4 or len(parts[1]) != 2:
        raise BadMonth(text)
    try:
        first = date(int(parts[0]), int(parts[1]), 1)
    except ValueError:
        raise BadMonth(text) from None
    months = offered_months(today)
    if not months[-1] <= first <= months[0]:
        raise BadMonth(text)
    return first


def month_bounds(zone: ZoneInfo, first: date) -> tuple[datetime, datetime]:
    """The moments (UTC) the month begins and the next one begins, in the club's zone."""
    start = datetime.combine(first, time.min, tzinfo=zone).astimezone(UTC)
    end = datetime.combine(add_months(first, 1), time.min, tzinfo=zone).astimezone(UTC)
    return start, end


def aware(value: datetime) -> datetime:
    """A stored moment as an aware UTC datetime (SQLite gives it back without a zone)."""
    return value if value.tzinfo is not None else value.replace(tzinfo=UTC)


def club_zone(session: Session, ctx: ClubContext) -> ZoneInfo:
    return ctx.zone or clock.club_timezone(session, ctx.club_id)


# ---- the summary ---------------------------------------------------------------------------


@dataclass
class Section:
    key: str
    title_key: str
    template: str
    icon: str
    data: SectionData
    spec: SummarySection


@dataclass
class Summary:
    month: date  # first day
    sections: list[Section] = field(default_factory=list)

    @property
    def previous(self) -> date:
        return add_months(self.month, -1)

    @property
    def empty(self) -> bool:
        return not self.sections


def module_on(session: Session, ctx: ClubContext, module: str) -> bool:
    """The module is installed, switched on for the viewer's club and role and not
    hidden from the viewer."""
    return (
        module in registry
        and ModuleAccess(session, ctx.club_id).is_enabled(module, ctx.actor.role)
        and not module_hidden(session, ctx.actor, module)
    )


def sections_for(session: Session, ctx: ClubContext) -> list[tuple[str, SummarySection]]:
    """The contributions to ``summary.section`` the viewer's club and role have on, in
    their order. A module switched off (or hidden from the viewer) contributes nothing."""
    access = ModuleAccess(session, ctx.club_id)
    role = ctx.actor.role

    def on(module: str) -> bool:
        return access.is_enabled(module, role) and not module_hidden(session, ctx.actor, module)

    out = []
    for module, item in registry.extensions(SUMMARY_SECTION):
        if not isinstance(item, SummarySection):
            raise TypeError(f"{module}: {SUMMARY_SECTION} items must be SummarySection")
        if on(module) and all(on(m) for m in item.requires):
            out.append((module, item))
    return sorted(out, key=lambda pair: pair[1].order)


class SummaryService:
    def __init__(self, session: Session, ctx: ClubContext) -> None:
        self.session = session
        self.ctx = ctx
        self.perms = PermissionService(session, ctx.actor)

    def require_read(self) -> None:
        self.perms.require(f"{SUMMARY}.read")

    def club_started(self, first: date) -> bool:
        """Did the club exist before the month ended?"""
        club = self.session.get(Club, self.ctx.club_id)
        if club is None:
            return False
        _start, end = month_bounds(club_zone(self.session, self.ctx), first)
        return aware(club.created_at) < end

    def build(self, first: date, only: Callable[[SummarySection], bool] | None = None) -> Summary:
        """The month as the viewer may see it; ``only`` picks the sections to build."""
        self.require_read()
        out = Summary(first)
        if not self.club_started(first):
            return out
        for _module, spec in sections_for(self.session, self.ctx):
            if only is not None and not only(spec):
                continue
            data = spec.build(self.session, self.ctx, first)
            if data is not None:
                out.sections.append(
                    Section(spec.key, spec.title_key, spec.template, spec.icon, data, spec)
                )
        return out


def figure(value: Any, previous: Any) -> dict[str, Any]:
    """A number of the month with the one of the month before and the difference."""
    return {"value": value, "previous": previous, "change": value - previous}
