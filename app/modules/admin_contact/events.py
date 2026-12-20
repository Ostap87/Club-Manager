"""Domain events of the admin_contact module."""

from __future__ import annotations

from dataclasses import dataclass

from app.core.events.bus import DomainEvent


@dataclass(frozen=True, kw_only=True)
class AdminContactReceived(DomainEvent):
    """A coach left a message for the administrator of the installation. The
    notifications module tells the super-administrator in the application; nobody else
    hears of it."""

    message_id: str
