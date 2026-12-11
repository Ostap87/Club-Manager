"""In-process domain event bus.

Events are published inside a unit of work and dispatched only after the transaction
commits, so subscribers never see rolled-back state. Subscriber failures are logged and
isolated; they never break the publishing request. The interface is deliberately small
so it can later be backed by an outbox table or a broker without touching publishers.
"""

from __future__ import annotations

import logging
from collections import defaultdict
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any, TypeVar

from sqlalchemy import event
from sqlalchemy.orm import Session

from app.core.db import utcnow

log = logging.getLogger(__name__)


@dataclass(frozen=True, kw_only=True)
class DomainEvent:
    club_id: str
    actor_id: str | None = None
    occurred_at: datetime = field(default_factory=utcnow)

    @property
    def name(self) -> str:
        return type(self).__name__


E = TypeVar("E", bound=DomainEvent)
Handler = Callable[[Any], None]


class EventBus:
    def __init__(self) -> None:
        self._handlers: dict[type[DomainEvent], list[Handler]] = defaultdict(list)

    def subscribe(self, event_type: type[E], handler: Callable[[E], None]) -> None:
        self._handlers[event_type].append(handler)

    def clear(self) -> None:
        self._handlers.clear()

    def dispatch(self, evt: DomainEvent) -> None:
        for etype, handlers in self._handlers.items():
            if isinstance(evt, etype):
                for h in handlers:
                    try:
                        h(evt)
                    except Exception:
                        log.exception("Event handler failed for %s", evt.name)

    def publish(self, session: Session, evt: DomainEvent) -> None:
        """Queue an event; it is dispatched after ``session`` commits."""
        session.info.setdefault("pending_events", []).append(evt)


bus = EventBus()


def _after_commit(session: Session) -> None:
    events: list[DomainEvent] = session.info.pop("pending_events", [])
    for evt in events:
        bus.dispatch(evt)


def _after_rollback(session: Session) -> None:
    session.info.pop("pending_events", None)


_installed = False


def install_event_hooks() -> None:
    global _installed
    if _installed:
        return
    event.listen(Session, "after_commit", _after_commit)
    event.listen(Session, "after_soft_rollback", lambda s, _t: _after_rollback(s))
    _installed = True
