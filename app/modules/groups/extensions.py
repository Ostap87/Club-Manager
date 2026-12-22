"""Extension point owned by the groups module.

``groups.session_notice``: the module that can tell the personal cabinets something says
whom a notice about a changed training would reach. A contribution is a plain function
``(session, club id, athlete ids, today) -> NoticeReach fields as a mapping, or None``
when nothing can be sent now (the cabinets are closed); a module that does not depend on
groups contributes it under the string key and imports nothing of this module. The
notice itself is sent on the event ``SessionNoticeSent``
(``app.modules.groups.sessions``), after somebody confirmed it.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import date
from typing import Any

from sqlalchemy.orm import Session

from app.core.modules.registry import ModuleAccess, registry

SESSION_NOTICE = "groups.session_notice"


@dataclass(frozen=True)
class NoticeReach:
    """Whom a notice reaches: personal cabinets, by each person's own channels."""

    athlete_ids: tuple[str, ...] = ()  # athletes with at least one cabinet that hears it
    accounts: int = 0  # cabinets: every one gets it in the application
    telegram: int = 0  # ... of them also in Telegram
    email: int = 0  # ... and by e-mail
    # "08:00": Telegram and e-mail wait until then (the quiet hours are on now).
    quiet_until: str | None = None


def notice_reach(
    session: Session, club_id: str, athlete_ids: Sequence[str], today: date
) -> NoticeReach | None:
    """The reach by the module that sends notices; None when none is on for the club."""
    access = ModuleAccess(session, club_id)
    for module, reach in registry.extensions(SESSION_NOTICE):
        if not callable(reach) or not access.is_enabled(module):
            continue
        found: Mapping[str, Any] | None = reach(session, club_id, athlete_ids, today)
        if found is not None:
            return NoticeReach(**found)
    return None
