"""Settings page of the program's sections (``/admin/modules``): which module is on for
the club, for the coaches and for the cabinets (web + API) and its service."""

from __future__ import annotations

from typing import Annotated, Any

from fastapi import APIRouter, Form, HTTPException
from fastapi.responses import Response
from pydantic import BaseModel
from sqlalchemy.orm import Session

from app.core.admin.common import _unprocessable
from app.core.auth.deps import AdminActor, DbSession
from app.core.context import Actor
from app.core.errors import ValidationFailed
from app.core.models import Role
from app.core.modules.registry import ModuleAccess, registry
from app.core.rbac.service import PermissionDenied
from app.core.web.templating import PageDep, redirect

# Mounted under the admin routers (``app/core/admin/router.py``), which add the admin
# area's guard: /admin{path} and /api/v1/admin{path}.
web = APIRouter(include_in_schema=False)
api = APIRouter(tags=["admin"])


# ---- service ------------------------------------------------------------------------------


class ModuleToggleService:
    ROLES = ("*", Role.COACH.value, Role.ATHLETE.value)

    def __init__(self, db: Session, actor: Actor) -> None:
        if not actor.is_admin:
            raise PermissionDenied("admin.modules")
        assert actor.club_id is not None
        self.db = db
        self.access = ModuleAccess(db, actor.club_id)

    def state(self) -> list[dict[str, Any]]:
        out = []
        for spec in registry.all():
            if not spec.toggleable:
                continue
            settings = self.access._load()
            out.append(
                {
                    "name": spec.name,
                    "label_key": spec.label_key,
                    "roles": {r: settings.get((spec.name, r), True) for r in self.ROLES},
                }
            )
        return out

    def set(self, module: str, role: str, enabled: bool) -> None:
        spec = registry.get(module)
        if spec is None or not spec.toggleable or role not in self.ROLES:
            raise ValidationFailed({"module": "validation.invalid_choice"})
        self.access.set(module, role, enabled)
        self.db.commit()


# ---- web ----------------------------------------------------------------------------------


@web.get("/modules")
def modules_page(page: PageDep, db: DbSession, actor: AdminActor) -> Response:
    return page.render(
        "core/admin/modules.html",
        modules=ModuleToggleService(db, actor).state(),
        roles=ModuleToggleService.ROLES,
        tab="modules",
    )


@web.post("/modules")
def modules_set(
    page: PageDep,
    db: DbSession,
    actor: AdminActor,
    module: Annotated[str, Form()],
    role: Annotated[str, Form()],
    enabled: Annotated[bool, Form()] = False,
) -> Response:
    try:
        ModuleToggleService(db, actor).set(module, role, enabled)
    except ValidationFailed as e:
        raise HTTPException(422) from e
    return redirect("/admin/modules", flash=("success", "common.saved"), htmx=page.is_htmx)


# ---- API ----------------------------------------------------------------------------------


class ModuleToggleIn(BaseModel):
    module: str
    role: str = "*"
    enabled: bool


@api.get("/modules")
def api_modules(db: DbSession, actor: AdminActor) -> list[dict[str, Any]]:
    return ModuleToggleService(db, actor).state()


@api.put("/modules", status_code=204)
def api_module_set(body: ModuleToggleIn, db: DbSession, actor: AdminActor) -> Response:
    try:
        ModuleToggleService(db, actor).set(body.module, body.role, body.enabled)
    except ValidationFailed as e:
        raise _unprocessable(e) from e
    return Response(status_code=204)
