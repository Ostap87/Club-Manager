"""Per-request actor context, available to the audit hook and services via a contextvar."""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass, field
from datetime import date, datetime
from zoneinfo import ZoneInfo

from app.core.models import ClubRole, Role


@dataclass(frozen=True)
class Actor:
    user_id: str | None
    display_name: str | None
    club_id: str | None
    role: Role | None
    is_superadmin: bool = False
    ip: str | None = None
    athlete_id: str | None = None  # Phase 2: athlete self-service scope
    # The person's role in the club (head coach, assistant, parent...); ``role`` is its tier.
    club_role: ClubRole | None = None
    # The browser the session was opened from (``KnownDevice.id``).
    device_id: str | None = None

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

    It is also the club's clock: ``ctx.today()`` and ``ctx.local_now()`` answer in the
    club's time zone (see ``app.core.clock``); use them instead of ``date.today()`` and
    ``datetime.now()``."""

    club_id: str
    actor: Actor
    include_deleted: bool = field(default=False)
    # The club's time zone when whoever built the context already knows it (the request's
    # ``ClubCtx`` dependency and ``app.core.clock.club_context`` do, so the zone is found
    # once); else it is looked up at each call.
    zone: ZoneInfo | None = field(default=None, repr=False, compare=False)

    def local_now(self) -> datetime:
        """The club's wall clock: an aware datetime in the club's zone, for display and
        for taking the date or the time of day. Never store it, bind it into a query or
        compare it with a column (SQLite would keep the local digits as if they were
        UTC): a stored moment is ``app.core.db.utcnow()``."""
        from app.core import clock  # the clock builds contexts, so it imports this module

        return clock.local_now_in(self.zone or clock.zone_of(self.club_id))

    def today(self) -> date:
        """Which day it is in the club."""
        return self.local_now().date()
