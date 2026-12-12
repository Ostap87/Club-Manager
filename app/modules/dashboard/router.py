from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from fastapi import APIRouter
from fastapi.responses import Response

from app.core.auth.deps import ClubCtx, DbSession, Perms
from app.core.models import Club
from app.core.modules.registry import ModuleAccess, registry
from app.core.rbac.service import PermissionDenied
from app.core.ui import hidden_ui
from app.core.web.templating import PageDep, redirect
from app.modules.dashboard.widgets import ONBOARDING_DISMISSED

web = APIRouter(include_in_schema=False)


@dataclass
class RenderedWidget:
    key: str
    template: str
    width: int
    context: dict[str, Any]


@web.post("/dashboard/first-steps/dismiss")
def dismiss_first_steps(db: DbSession, ctx: ClubCtx) -> Response:
    if not ctx.actor.is_admin:
        raise PermissionDenied("admin")
    club = db.get(Club, ctx.club_id)
    if club is not None:
        club.settings = {**(club.settings or {}), ONBOARDING_DISMISSED: True}
        db.commit()
    return redirect("/")


@web.get("/")
def dashboard(page: PageDep, db: DbSession, ctx: ClubCtx, perms: Perms) -> Response:
    access = ModuleAccess(db, ctx.club_id)
    hidden = hidden_ui(db, ctx.actor)
    widgets: list[tuple[int, RenderedWidget]] = []
    for spec in registry.all():
        if not access.is_enabled(spec.name, ctx.actor.role):
            continue
        # A hidden section (its first menu entry) takes its widgets with it.
        if spec.nav and spec.nav[0].hideable and spec.nav[0].ui_key in hidden:
            continue
        for w in spec.widgets:
            if w.admin_only and not ctx.actor.is_admin:
                continue
            if w.permission and not perms.can(w.permission):
                continue
            if w.ui_key in hidden:  # hidden by the administrator (Interface)
                continue
            context = w.context(db, ctx)
            if not context:  # a widget may opt out for this user by returning {}
                continue
            widgets.append((w.order, RenderedWidget(w.key, w.template, w.width, context)))
    widgets.sort(key=lambda x: x[0])
    return page.render("dashboard/index.html", widgets=[w for _, w in widgets])
