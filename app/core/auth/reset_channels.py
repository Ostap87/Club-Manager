"""Other ways than e-mail to deliver a password reset link, without the core importing a
module.

A module that can reach a person outside the program (notifications, through the
Telegram chat the person linked and confirmed with a one-time code) contributes a
:class:`ResetChannel` to the ``core.reset_channel`` extension point. The reset sends the
same single-use link through every channel that reaches the account, in addition to the
letter. The core never learns the address of the person on a channel (a chat id): it
names the account, the channel finds the address itself, both when it is asked whether it
reaches the account and when it sends.

A channel never raises for delivery problems and never logs addresses or texts.
"""

from __future__ import annotations

import logging
from datetime import datetime
from typing import Protocol, runtime_checkable

from sqlalchemy.orm import Session

from app.core.config import Settings
from app.core.modules.registry import ModuleAccess, registry

log = logging.getLogger("scm.auth")

RESET_CHANNEL_EXTENSION_POINT = "core.reset_channel"


@runtime_checkable
class ResetChannel(Protocol):
    key: str  # stable name, e.g. "telegram"
    label_key: str  # i18n key of the channel's name on the account page

    def configured(self, session: Session, settings: Settings, club_id: str) -> bool:
        """Can the channel send anything for this club (a bot token, and so on)?"""
        ...

    def reaches(self, session: Session, settings: Settings, user_id: str) -> bool:
        """Has the account a confirmed address on this channel?"""
        ...

    def send(
        self, session: Session, settings: Settings, club_id: str, user_id: str, text: str
    ) -> bool:
        """Send one plain-text message to the account; False when it could not be sent."""
        ...


def channels_for(session: Session, settings: Settings, club_id: str) -> list[ResetChannel]:
    """The channels switched on and set up for this club, in module load order."""
    access = ModuleAccess(session, club_id)
    out: list[ResetChannel] = []
    for module, item in registry.extensions(RESET_CHANNEL_EXTENSION_POINT):
        if not isinstance(item, ResetChannel) or not access.is_enabled(module):
            continue
        try:
            if item.configured(session, settings, club_id):
                out.append(item)
        except Exception:  # a broken channel must not break the sign-in page
            log.exception("Reset channel of module %s failed to answer", module)
    return out


def channel_by_key(
    session: Session, settings: Settings, club_id: str, key: str
) -> ResetChannel | None:
    return next((c for c in channels_for(session, settings, club_id) if c.key == key), None)


def reaching(
    session: Session, settings: Settings, club_ids: list[str], user_id: str
) -> dict[str, tuple[str, ResetChannel]]:
    """Channel key -> (club id, channel) for every channel that reaches the account; the
    club is the first of ``club_ids`` where the channel is on."""
    out: dict[str, tuple[str, ResetChannel]] = {}
    for club_id in club_ids:
        for channel in channels_for(session, settings, club_id):
            if channel.key in out:
                continue
            try:
                if channel.reaches(session, settings, user_id):
                    out[channel.key] = (club_id, channel)
            except Exception:
                log.exception("Reset channel %s failed to answer", channel.key)
    return out


def forget_channels(session: Session, user_id: str) -> None:
    """Every module drops the account's address on its channel, also one that is off now.
    A channel may leave out ``forget(session, user_id)``. Not committed."""
    for _module, item in registry.extensions(RESET_CHANNEL_EXTENSION_POINT):
        forget = getattr(item, "forget", None)
        if forget is not None:
            forget(session, user_id)


def forget_channels_since(session: Session, user_id: str, moment: datetime) -> None:
    """The same for an address linked at this moment or later (``forget_since``), and for
    a link still being made. A channel without it drops the address. Not committed."""
    for _module, item in registry.extensions(RESET_CHANNEL_EXTENSION_POINT):
        since = getattr(item, "forget_since", None)
        if since is not None:
            since(session, user_id, moment)
        elif (forget := getattr(item, "forget", None)) is not None:
            forget(session, user_id)


__all__ = [
    "RESET_CHANNEL_EXTENSION_POINT",
    "ResetChannel",
    "channel_by_key",
    "channels_for",
    "forget_channels",
    "forget_channels_since",
    "reaching",
]
