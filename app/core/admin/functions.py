"""Settings page of the program's functions (``/admin/modules``): which function is on
for the club, for the coaches and for the cabinets (web + API), and its service.

A function is one installed module. Its switches, its needs and who it is for come from
``ModuleSpec`` (``toggleable``, ``audiences``, ``requires``, ``area``); how they combine
is decided by ``ModuleAccess.is_enabled`` alone (settings specification 4.2)."""

from __future__ import annotations

from typing import Annotated, Any
from urllib.parse import urlencode

from fastapi import Form, HTTPException
from fastapi.responses import Response
from pydantic import BaseModel
from sqlalchemy.orm import Session

from app.core import ui
from app.core.auth.deps import AdminActor, DbSession, SettingsDep
from app.core.context import Actor
from app.core.errors import ValidationFailed
from app.core.i18n import get_translator
from app.core.models import Role
from app.core.modules.registry import CABINET, ModuleAccess, ModuleSpec, registry
from app.core.rbac.service import PermissionDenied
from app.core.web.release import APIRouter
from app.core.web.templating import FLASH_COOKIE, PageDep, redirect

# Mounted under the admin routers (``app/core/admin/router.py``), which add the admin
# area's guard: /admin{path} and /api/v1/admin{path}.
web = APIRouter(include_in_schema=False)
api = APIRouter(tags=["admin"])

CLUB = "*"
# The level of a switch in the texts of the page: admin.modules.{for,flash,confirm}.<level>.
LEVELS = {CLUB: "club", Role.COACH.value: "coaches", Role.ATHLETE.value: "cabinet"}
# Groups of the page, in this order: base functions first, the service ones last.
AREAS = ("base", "athletes", "training", "competitions", "comms", "data", "club", "service")


def area_label_key(area: str) -> str:
    return f"admin.modules.area.{area}" if area in ("base", "service") else f"nav.group.{area}"


class FunctionRefused(ValidationFailed):
    """A switch the server does not make; ``name`` is the function the message names."""

    def __init__(self, key: str, name: str | None = None) -> None:
        super().__init__({"module": key})
        self.key = key
        self.name = name


# ---- service ------------------------------------------------------------------------------


class ModuleToggleService:
    ROLES = (CLUB, Role.COACH.value, Role.ATHLETE.value)

    def __init__(self, db: Session, actor: Actor) -> None:
        if not actor.is_admin:
            raise PermissionDenied("admin.modules")
        assert actor.club_id is not None
        self.db = db
        self.club_id = actor.club_id
        self.access = ModuleAccess(db, actor.club_id)

    def _needs(self, spec: ModuleSpec) -> set[str]:
        """Every function this one needs, directly or through another one."""
        out: set[str] = set()
        todo = list(spec.requires)
        while todo:
            name = todo.pop()
            if name not in out:
                out.add(name)
                need = registry.get(name)
                todo.extend(need.requires if need else ())
        return out

    def dependents(self, module: str) -> list[str]:
        """Functions that work now and would stop working with this one off."""
        return [
            s.name
            for s in registry.all()
            if s.name != module and module in self._needs(s) and self.access.is_enabled(s.name)
        ]

    def cabinet_off(self, spec: ModuleSpec) -> bool:
        return (
            Role.ATHLETE.value in spec.audiences
            and spec.name != CABINET
            and CABINET in registry
            and not self.access.is_enabled(CABINET, Role.ATHLETE)
        )

    def state(self) -> list[dict[str, Any]]:
        """Every installed function with its switches: ``roles`` maps each level to the
        stored switch, or None where the function has no switch (a base function, or an
        audience it has nothing for)."""
        hidden = ui.hidden_for(self.db, self.club_id, None)
        out = []
        for spec in registry.all():
            base = not spec.toggleable
            roles: dict[str, bool | None] = {
                r: None
                if base or (r != CLUB and r not in spec.audiences)
                else self.access.stored(spec.name, r)
                for r in self.ROLES
            }
            area = "base" if base else spec.function_area
            out.append(
                {
                    "name": spec.name,
                    "label_key": spec.label_key,
                    "about_key": spec.about_key,
                    "area": area if area in AREAS else "service",
                    "base": base,
                    "audiences": list(spec.audiences),
                    "roles": roles,
                    "requires": list(spec.requires),
                    "missing": [] if base else self.access.missing(spec.name),
                    "dependents": self.dependents(spec.name),
                    "cabinet_off": self.cabinet_off(spec),
                    "works": self.access.is_enabled(spec.name),
                    "for_coaches": self.access.is_enabled(spec.name, Role.COACH),
                    "hideable": bool(spec.all_ui_elements()),
                    "all_hidden": ui.all_hidden_by_default(
                        self.db, self.club_id, spec.name, hidden=hidden
                    ),
                }
            )
        return out

    def set(self, module: str, role: str, enabled: bool) -> None:
        spec = registry.get(module)
        if spec is None or not spec.toggleable or role not in self.ROLES:
            raise ValidationFailed({"module": "validation.invalid_choice"})
        if role != CLUB:
            if role not in spec.audiences:
                raise FunctionRefused("admin.modules.error.na")
            if not self.access.stored(module, CLUB):
                raise FunctionRefused("admin.modules.error.club_off")
        missing = self.access.missing(module)
        if enabled and missing:
            raise FunctionRefused("admin.modules.error.needs", missing[0])
        if role == Role.ATHLETE.value and self.cabinet_off(spec):
            raise FunctionRefused("admin.modules.error.cabinet_off")
        self.access.set(module, role, enabled)  # module_setting is audited
        self.db.commit()


# ---- web ----------------------------------------------------------------------------------


@web.get("/modules")
def modules_page(
    page: PageDep, db: DbSession, actor: AdminActor, focus: str = "", refused: str = ""
) -> Response:
    functions = ModuleToggleService(db, actor).state()
    label = {f["name"]: page.t.gettext(f["label_key"]) for f in functions}
    for f in functions:
        f["missing_labels"] = [label[n] for n in f["missing"]]
        f["dependent_labels"] = [label[n] for n in f["dependents"]]
    groups: list[dict[str, Any]] = [
        {
            "area": area,
            "label_key": area_label_key(area),
            "functions": sorted(
                (f for f in functions if f["area"] == area), key=lambda f: label[f["name"]]
            ),
        }
        for area in AREAS
    ]
    for g in groups:
        g["names"] = ", ".join(label[f["name"]] for f in g["functions"])
    extra: dict[str, Any] = {}
    # The toast after a switch names the function (the flash cookie carries a key only).
    module = focus.split(":", 1)[0]
    raw = page.request.cookies.get(FLASH_COOKIE, "")
    level, _, key = raw.partition(":")
    if key.startswith("admin.modules.flash.") and module in label and page.t.has(key):
        extra["flash"] = {"level": level, "message": page.t.gettext(key, name=label[module])}
    elif key.startswith("admin.modules.error.") and page.t.has(key):
        extra["flash"] = {
            "level": level,
            "message": page.t.gettext(key, name=label.get(refused, "")),
        }
    return page.render(
        "core/admin/modules.html",
        groups=[g for g in groups if g["functions"]],
        labels=label,
        roles=ModuleToggleService.ROLES,
        levels=LEVELS,
        focus=focus,
        tab="modules",
        **extra,
    )


@web.post("/modules")
def modules_set(
    page: PageDep,
    db: DbSession,
    actor: AdminActor,
    module: Annotated[str, Form(max_length=64)],
    role: Annotated[str, Form(max_length=16)],
    enabled: Annotated[bool, Form()] = False,
) -> Response:
    # No #fragment: browsers skip autofocus when the address has one; autofocus scrolls
    # the switch into view anyway.
    back = f"/admin/modules?{urlencode({'focus': f'{module}:{role}'})}"
    try:
        ModuleToggleService(db, actor).set(module, role, enabled)
    except FunctionRefused as e:
        # The reason goes back as a toast; the function it names travels in the address.
        if e.name:
            back += "&" + urlencode({"refused": e.name})
        return redirect(back, flash=("error", e.key), htmx=page.is_htmx)
    except ValidationFailed as e:
        raise HTTPException(422) from e
    state = "on" if enabled else "off"
    return redirect(
        back,
        flash=("success", f"admin.modules.flash.{LEVELS[role]}.{state}"),
        htmx=page.is_htmx,
    )


# ---- API ----------------------------------------------------------------------------------


class ModuleToggleIn(BaseModel):
    module: str
    role: str = CLUB
    enabled: bool


@api.get("/modules")
def api_modules(db: DbSession, actor: AdminActor) -> list[dict[str, Any]]:
    return ModuleToggleService(db, actor).state()


@api.put("/modules", status_code=204)
def api_module_set(
    body: ModuleToggleIn, db: DbSession, settings: SettingsDep, actor: AdminActor
) -> Response:
    """422 on a refusal: ``errors.module`` has the reason's key, ``message`` its text and
    ``params.name`` the label of the function it names."""
    try:
        ModuleToggleService(db, actor).set(body.module, body.role, body.enabled)
    except FunctionRefused as e:
        t = get_translator(settings.default_locale)
        spec = registry.get(e.name) if e.name else None
        name = t.gettext(spec.label_key) if spec else ""
        detail: dict[str, Any] = {"errors": e.errors, "message": t.gettext(e.key, name=name)}
        if e.name:
            detail["params"] = {"name": name}
        raise HTTPException(422, detail=detail) from e
    except ValidationFailed as e:
        raise HTTPException(422, detail={"errors": e.errors}) from e
    return Response(status_code=204)
