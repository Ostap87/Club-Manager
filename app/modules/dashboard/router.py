from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from fastapi import APIRouter
from fastapi.responses import Response

from app.core.auth.deps import ClubCtx, DbSession, Perms
from app.core.modules.registry import ModuleAccess, registry
from app.core.web.templating import PageDep

web = APIRouter(include_in_schema=False)


@dataclass
class RenderedWidget:
    key: str
    template: str
    width: int
    context: dict[str, Any]


@web.get("/")
def dashboard(page: PageDep, db: DbSession, ctx: ClubCtx, perms: Perms) -> Response:
    access = ModuleAccess(db, ctx.club_id)
    widgets: list[tuple[int, RenderedWidget]] = []
    for spec in registry.all():
        if not access.is_enabled(spec.name, ctx.actor.role):
            continue
        for w in spec.widgets:
            if w.admin_only and not ctx.actor.is_admin:
                continue
            if w.permission and not perms.can(w.permission):
                continue
            context = w.context(db, ctx)
            if not context:  # a widget may opt out for this user by returning {}
                continue
            widgets.append((w.order, RenderedWidget(w.key, w.template, w.width, context)))
    widgets.sort(key=lambda x: x[0])
    return page.render("dashboard/index.html", widgets=[w for _, w in widgets])
