"""Outgoing mail for the core (password reset), without the core importing a module.

The core does not speak SMTP. A module that does (notifications) contributes a
:class:`Mailer` to the ``core.mailer`` extension point; the core asks
:func:`mailer_for` for the first one that is switched on for the club and has its mail
configured. No mailer: features that need mail are hidden (the "forgot password" link)
and their routes answer 404.

A mailer never raises for delivery problems and never logs addresses, subjects or texts.
In ``dev`` / ``test`` it may write a short line to the log instead of sending (dry run).
"""

from __future__ import annotations

import logging
from typing import Protocol, runtime_checkable

from sqlalchemy.orm import Session

from app.core.config import Settings
from app.core.modules.registry import ModuleAccess, registry

log = logging.getLogger("scm.mailer")

MAILER_EXTENSION_POINT = "core.mailer"


@runtime_checkable
class Mailer(Protocol):
    def configured(self, session: Session, settings: Settings, club_id: str) -> bool:
        """Is mail set up for this club (on the page or in the server's settings)?"""
        ...

    def send(
        self, session: Session, settings: Settings, club_id: str, to: str, subject: str, text: str
    ) -> bool:
        """Send one plain-text message; False when it could not be sent."""
        ...


def mailer_for(session: Session, settings: Settings, club_id: str) -> Mailer | None:
    """The mailer that will send this club's mail, or None when there is none."""
    access = ModuleAccess(session, club_id)
    for module, item in registry.extensions(MAILER_EXTENSION_POINT):
        if not isinstance(item, Mailer) or not access.is_enabled(module):
            continue
        try:
            if item.configured(session, settings, club_id):
                return item
        except Exception:  # a broken mailer must not break the sign-in page
            log.exception("Mailer of module %s failed to answer", module)
    return None
