"""A minimal pluggable module used only by tests (resources, nav, API, toggles)."""

from pathlib import Path

from fastapi import APIRouter, Depends

from app.core.auth.deps import Perms, require_permission
from app.core.modules.registry import ModuleSpec, NavItem
from app.core.rbac.permissions import Resource

api = APIRouter(prefix="/sample", tags=["sample"])


@api.get("/items", dependencies=[Depends(require_permission("sample.item.read"))])
def list_items() -> list[str]:
    return ["one", "two"]


@api.post("/items", status_code=201)
def create_item(perms: Perms) -> dict[str, str]:
    decision = perms.require("sample.item.create", allow_propose=True)
    return {"decision": decision.value}


@api.delete("/items/{item_id}", status_code=204)
def delete_item(item_id: str, perms: Perms) -> None:
    perms.require("sample.item.delete")


module = ModuleSpec(
    name="sample",
    label_key="module.sample",
    package_dir=Path(__file__).parent,
    resources=[
        Resource("sample.item", "perm.sample.item", "sample"),
        Resource("sample.secret", "perm.sample.secret", "sample", admin_only=True),
        Resource("sample.flag", "perm.sample.flag", "sample", supports_propose=False),
    ],
    nav=[NavItem("nav.sample", "/sample", "home", permission="sample.item.read", order=50)],
    api_router=api,
)
