"""What the pages say about the sign-in itself, above their content
(``core/partials/_sign_in_notices.html``): a sign-in from a new device to answer about, the
days left to set two-step sign-in up, the invitation to do it."""

from __future__ import annotations

import logging
from typing import TYPE_CHECKING, Any

from app.core.auth import devices, second_step

if TYPE_CHECKING:
    from app.core.web.templating import Page

log = logging.getLogger("scm.auth")

NOTHING: dict[str, Any] = {"devices": [], "second_step": None}
START_PAGE = "/"


def sign_in_notices(page: Page) -> dict[str, Any]:
    """Never breaks a page: a failure is logged and nothing is said."""
    auth = page.auth
    actor = getattr(page.request.state, "actor", None)
    path = page.request.url.path
    if auth is None or actor is None or actor.club_id is None or page.is_htmx:
        return NOTHING
    if auth.user.must_change_password or path.startswith(second_step.SETUP_PATH):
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
                start_page=path == START_PAGE,
            ),
        }
    except Exception:
        log.exception("The sign-in notices failed")
        return NOTHING
