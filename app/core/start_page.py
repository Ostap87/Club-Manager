"""Which page "/" opens for a person: the dashboard, or a page a module offers instead.

A module contributes a ``HomePage`` to the extension point ``home.page``. An athlete's
account has the personal cabinet there and never sees the dashboard. A coach starts on
"Today", but the dashboard stays the coach's page too: ``DASHBOARD_HREF`` opens it, and the
menu links to it (``home_href``) while "/" leads somewhere else."""

from __future__ import annotations

from sqlalchemy.orm import Session

from app.core.context import ClubContext
from app.core.modules.registry import (
    HOME_PAGE_EXTENSION_POINT,
    HomePage,
    ModuleAccess,
    registry,
)
from app.core.ui import module_hidden

DASHBOARD_HREF = "/?home=1"


def start_page(session: Session, ctx: ClubContext) -> str | None:
    """Where "/" sends the actor; None: the dashboard. The first contribution of a module
    that is on for the actor, not hidden from them, and that agrees (``HomePage.when``)."""
    role = ctx.actor.role.value if ctx.actor.role is not None else ""
    access = ModuleAccess(session, ctx.club_id)
    for name, item in registry.extensions(HOME_PAGE_EXTENSION_POINT):
        if (
            isinstance(item, HomePage)
            and role in item.roles
            and access.is_enabled(name, ctx.actor.role)
            and not module_hidden(session, ctx.actor, name)
            and (item.when is None or item.when(session, ctx))
        ):
            return item.href
    return None


def home_href(session: Session, ctx: ClubContext) -> str:
    """The address of the dashboard for this person."""
    return "/" if start_page(session, ctx) is None else DASHBOARD_HREF
