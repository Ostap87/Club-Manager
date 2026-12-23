"""What the pages say about the sign-in itself, above their content
(``core/partials/_sign_in_notices.html``): a sign-in from a new device to answer about, the
days left to set two-step sign-in up, the invitation to do it."""

from __future__ import annotations

import logging
from typing import TYPE_CHECKING, Any

from app.core import clock
from app.core.auth import devices, second_step
from app.core.context import Actor
from app.core.start_page import start_page

if TYPE_CHECKING:
    from app.core.web.templating import Page

log = logging.getLogger("scm.auth")

# Pages that deal with the very thing a notice would speak of.
QUIET = (second_step.SETUP_PATH, "/account/devices/")
NOTHING: dict[str, Any] = {"devices": [], "second_step": None}


def _is_start(page: Page, actor: Actor, path: str) -> bool:
    """The page the person sees after signing in: the dashboard or a module's own."""
    if path == "/":
        return True
    found = start_page(page.db, clock.club_context(page.db, actor.club_id or "", actor))
    return found is not None and path == found


def sign_in_notices(page: Page) -> dict[str, Any]:
    """Never breaks a page: a failure is logged and nothing is said."""
    auth = page.auth
    actor = getattr(page.request.state, "actor", None)
    path = page.request.url.path
    if auth is None or actor is None or actor.club_id is None or page.is_htmx:
        return NOTHING
    if auth.user.must_change_password or path.startswith(QUIET):
        return NOTHING
    try:
        return {
            "devices": devices.notices(page.db, auth.user.id, auth.session),
            "second_step": second_step.reminder(
                page.db,
                page.settings,
                auth.user,
                actor.club_id,
                page.today(),
                start_page=_is_start(page, actor, path),
            ),
        }
    except Exception:
        log.exception("The sign-in notices failed")
        return NOTHING
