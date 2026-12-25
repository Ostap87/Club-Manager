"""Settings page "what coaches see" (``/admin/interface``): the parts of the interface
shown to coaches, for all of them or for one person (web + API)."""

from __future__ import annotations

from typing import Annotated, Any
from urllib.parse import urlencode

from fastapi import Form, HTTPException
from fastapi.responses import Response
from pydantic import BaseModel, Field

from app.core import ui
from app.core.admin.functions import AREAS, area_label_key
from app.core.admin.permissions import PermissionMatrixService
from app.core.auth.deps import AdminActor, DbSession
from app.core.context import Actor
from app.core.i18n import Translator
from app.core.models import Role
from app.core.modules.registry import ModuleAccess, registry
from app.core.web.release import APIRouter
from app.core.web.templating import PageDep, redirect

# Mounted under the admin routers (``app/core/admin/router.py``), which add the admin
# area's guard: /admin{path} and /api/v1/admin{path}.
web = APIRouter(include_in_schema=False)
api = APIRouter(tags=["admin"])


def _area(module: str) -> str:
    """The group of the menu the section stands in."""
    spec = registry.get(module)
    area = spec.function_area if spec is not None else ""
    return area if area in AREAS else "service"


def _ui_state(db: DbSession, actor: AdminActor, user: str) -> dict[str, Any]:
    assert actor.club_id is not None
    coaches = PermissionMatrixService(db, actor).coaches()
    if user != ui.DEFAULT and user not in {c.id for c in coaches}:
        raise HTTPException(404)
    svc = ui.UiSettingsService(db, actor.club_id)
    defaults = svc.rows(ui.DEFAULT)
    overrides = svc.rows(user) if user != ui.DEFAULT else {}
    effective = ui.hidden_for(db, actor.club_id, None if user == ui.DEFAULT else user)
    hidden = ui.hidden_for(db, actor.club_id, None)
    sections = [
        {
            "module": s.module,
            "label_key": s.label_key,
            # Off for the club or for the coaches: no switches here (they would do nothing).
            "off": s.off,
            "area": _area(s.module),
            "all_hidden": ui.all_hidden_by_default(db, actor.club_id, s.module, hidden=hidden),
            "elements": [
                {
                    "key": e.key,
                    "kind": e.key.split(":", 1)[0],  # nav, widget or ui (part of a page)
                    "label_key": e.label_key,
                    "parent": e.parent,
                    "default_visible": defaults.get(e.key, True),
                    "override": overrides.get(e.key),
                    "visible": e.key not in effective,
                }
                for e in s.elements
            ],
        }
        for s in ui.ui_sections(db, actor.club_id)
    ]
    return {"user": user, "coaches": coaches, "sections": sections}


def _groups(sections: list[dict[str, Any]], t: Translator) -> list[dict[str, Any]]:
    """The sections by the groups of the menu, with what a closed group has to say."""
    out = []
    for area in AREAS:
        inside = [s for s in sections if s["area"] == area]
        if not inside:
            continue
        elements = [e for s in inside if not s["off"] for e in s["elements"]]
        out.append(
            {
                "area": area,
                "label_key": area_label_key(area),
                "names": ", ".join(t.gettext(s["label_key"]) for s in inside),
                "sections": inside,
                "keys": [e["key"] for e in elements],
                "hidden": sum(not e["visible"] for e in elements),
                "total": len(elements),
            }
        )
    return out


def _refuse_off(db: DbSession, actor: Actor, element: str) -> None:
    """An element of a function that is off for the club or for the coaches is not set."""
    assert actor.club_id is not None
    module = ui.element_module(element)
    if module is not None and not ModuleAccess(db, actor.club_id).is_enabled(module, Role.COACH):
        raise HTTPException(422, detail={"errors": {"element": "admin.interface.error.off"}})


@web.get("/interface")
def interface_page(
    page: PageDep, db: DbSession, actor: AdminActor, user: str = ui.DEFAULT, focus: str = ""
) -> Response:
    """``focus``: the element just switched; its section is open and the switch has the
    focus again."""
    state = _ui_state(db, actor, user)
    state["target"] = state.pop("user")  # "user" is the signed-in user in the layout
    groups = _groups(state["sections"], page.t)
    return page.render(
        "core/admin/interface.html", tab="interface", focus=focus, groups=groups, **state
    )


@web.post("/interface")
def interface_set(
    page: PageDep,
    db: DbSession,
    actor: AdminActor,
    element: Annotated[str, Form(max_length=120)],
    user: Annotated[str, Form(max_length=26)] = ui.DEFAULT,
    state: Annotated[str, Form(max_length=8)] = "",
    visible: Annotated[bool, Form()] = False,
) -> Response:
    _ui_state(db, actor, user)  # validates the user
    _refuse_off(db, actor, element)
    assert actor.club_id is not None
    value: bool | None = visible if user == ui.DEFAULT else {"show": True, "hide": False}.get(state)
    try:
        ui.UiSettingsService(db, actor.club_id).set(element, user, value)
    except KeyError as e:
        raise HTTPException(422) from e
    db.commit()
    query = {"focus": element} if user == ui.DEFAULT else {"user": user, "focus": element}
    return redirect(
        f"/admin/interface?{urlencode(query)}", flash=("success", "common.saved"), htmx=page.is_htmx
    )


@web.post("/interface/reset")
def interface_reset(
    db: DbSession, actor: AdminActor, user: Annotated[str, Form(max_length=26)]
) -> Response:
    _ui_state(db, actor, user)
    assert actor.club_id is not None
    ui.UiSettingsService(db, actor.club_id).reset_user(user)
    db.commit()
    return redirect(f"/admin/interface?user={user}", flash=("success", "common.saved"))


class UiSettingIn(BaseModel):
    element: str = Field(max_length=120)
    user_id: str = Field(default=ui.DEFAULT, max_length=26)
    # Club default: true/false. A coach: true/false overrides the default, null follows it.
    visible: bool | None = None


@api.get("/interface")
def api_interface(db: DbSession, actor: AdminActor, user: str = ui.DEFAULT) -> dict[str, Any]:
    state = _ui_state(db, actor, user)
    state["coaches"] = [{"id": c.id, "display_name": c.display_name} for c in state["coaches"]]
    return state


@api.put("/interface", status_code=204)
def api_interface_set(body: UiSettingIn, db: DbSession, actor: AdminActor) -> Response:
    _ui_state(db, actor, body.user_id)
    _refuse_off(db, actor, body.element)
    assert actor.club_id is not None
    visible = True if body.user_id == ui.DEFAULT and body.visible is None else body.visible
    try:
        ui.UiSettingsService(db, actor.club_id).set(body.element, body.user_id, visible)
    except KeyError as e:
        raise HTTPException(422, "unknown element") from e
    db.commit()
    return Response(status_code=204)
