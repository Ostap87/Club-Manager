"""Per-request actor context, available to the audit hook and services via a contextvar."""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass, field
from datetime import date, datetime
from zoneinfo import ZoneInfo

from app.core.models import Role


@dataclass(frozen=True)
class Actor:
    user_id: str | None
    display_name: str | None
    club_id: str | None
    role: Role | None
    is_superadmin: bool = False
    ip: str | None = None
    athlete_id: str | None = None  # Phase 2: athlete self-service scope

    @property
    def is_admin(self) -> bool:
        return self.role == Role.ADMIN

    @property
    def is_system(self) -> bool:
        return self.user_id is None


SYSTEM = Actor(user_id=None, display_name="system", club_id=None, role=None)

_current: ContextVar[Actor] = ContextVar("current_actor", default=SYSTEM)


def current_actor() -> Actor:
    return _current.get()


@contextmanager
def acting_as(actor: Actor) -> Iterator[Actor]:
    token = _current.set(actor)
    try:
        yield actor
    finally:
        _current.reset(token)


@dataclass
class ClubContext:
    """Tenant scope passed to repositories. Every business query is filtered by club_id.

    It is also the club's clock: ``ctx.today()`` and ``ctx.now()`` answer in the club's
    time zone (see ``app.core.clock``); use them instead of ``date.today()`` and
    ``datetime.now()``."""

    club_id: str
    actor: Actor
    include_deleted: bool = field(default=False)
    # The club's time zone when whoever built the context already knows it (the request's
    # ``ClubCtx`` dependency does, so a request keeps one zone); else it is looked up.
    zone: ZoneInfo | None = field(default=None, repr=False, compare=False)

    def now(self) -> datetime:
        """The current moment as the club's wall clock shows it (an aware datetime)."""
        from app.core import clock  # the clock reads the options, which need this module

        return clock.now_in(self.zone or clock.zone_of(self.club_id))

    def today(self) -> date:
        """Which day it is in the club."""
        return self.now().date()
