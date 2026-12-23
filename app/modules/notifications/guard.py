"""Deliveries another module puts into this module's queue and answers for itself.

A module that queues messages of its own kinds (the broadcasts) contributes a
:class:`DeliveryGuard` under ``DELIVERY_GUARD``. Right before such a delivery is sent the
guard is asked instead of the rules of reminders and cabinet notices: whether the sender
still may send it, whether the person still may be told and still has this address.

A guarded message is written by a person and goes to many people, so it is sent at most
once: when the server stopped, or no answer came, while the message was on its way to
Telegram or the mail server, nobody knows whether it arrived, and the queue does not try
again by itself (the error is ``INTERRUPTED`` and no next attempt is planned). The module
that owns the message decides what to do with it.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass

from sqlalchemy.orm import Session

from app.core.modules.registry import registry
from app.modules.notifications.models import Delivery

DELIVERY_GUARD = "notifications.delivery_guard"
INTERRUPTED = "Interrupted"


@dataclass(frozen=True)
class DeliveryGuard:
    kinds: tuple[str, ...]
    # ``check(session, delivery)``: why it must not be sent (the delivery log), or None.
    check: Callable[[Session, Delivery], str | None]


def guards() -> dict[str, DeliveryGuard]:
    """The guards of the installed modules by the kind of the delivery."""
    found: dict[str, DeliveryGuard] = {}
    for module, guard in registry.extensions(DELIVERY_GUARD):
        if not isinstance(guard, DeliveryGuard):
            raise TypeError(f"{module}: {DELIVERY_GUARD} items must be DeliveryGuard")
        found.update(dict.fromkeys(guard.kinds, guard))
    return found
