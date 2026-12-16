"""In-process domain event bus.

Events are published inside a unit of work and dispatched only after the transaction
commits, so subscribers never see rolled-back state: after the commit of the outermost
transaction, when a subscriber's own session finds the rows. The release of a savepoint
dispatches nothing, and a savepoint that is rolled back takes the events published
inside it along (``app.core.db.after_commit``). Subscriber failures are logged and
isolated; they never break the publishing request. The interface is deliberately small
so it can later be backed by an outbox table or a broker without touching publishers.
"""

from __future__ import annotations

import logging
from collections import defaultdict
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import datetime
from functools import partial
from typing import Any, TypeVar

from sqlalchemy.orm import Session

from app.core.db import after_commit, utcnow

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
        """Queue an event; it is dispatched after the transaction of ``session`` is
        committed, in the order of publishing. Dropped when the transaction, or the
        savepoint the event was published in, is rolled back."""
        after_commit(session, partial(self.dispatch, evt))


bus = EventBus()
