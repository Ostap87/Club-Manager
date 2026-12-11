"""Per-request actor context, available to the audit hook and services via a contextvar."""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass, field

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
    """Tenant scope passed to repositories. Every business query is filtered by club_id."""

    club_id: str
    actor: Actor
    include_deleted: bool = field(default=False)
