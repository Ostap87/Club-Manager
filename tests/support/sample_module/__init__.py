"""A minimal pluggable module used only by tests (resources, nav, API, toggles, club
options of every kind)."""

from pathlib import Path

from fastapi import APIRouter, Depends

from app.core.auth.deps import Perms, require_permission
from app.core.modules.registry import ModuleSpec, NavItem
from app.core.options import (
    CLUB_OPTION_EXTENSION_POINT,
    ClubOption,
    OptionChoice,
    OptionKind,
)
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


GROUP = "sample.options.group"
OPTIONS = [
    ClubOption(
        key="sample.flag",
        kind=OptionKind.BOOL,
        default=False,
        label_key="sample.options.flag.label",
        hint_key="sample.options.flag.hint",
        affects=("all",),
        group=GROUP,
        order=10,
    ),
    ClubOption(
        key="sample.limit",
        kind=OptionKind.INT,
        default=5,
        label_key="sample.options.limit.label",
        hint_key="sample.options.limit.hint",
        affects=("all",),
        group=GROUP,
        order=20,
        min=1,
        max=10,
    ),
    ClubOption(
        key="sample.mode",
        kind=OptionKind.CHOICE,
        default="list",
        label_key="sample.options.mode.label",
        hint_key="sample.options.mode.hint",
        affects=("all",),
        group=GROUP,
        order=30,
        choices=(
            OptionChoice("list", "sample.options.mode.list"),
            OptionChoice("cards", "sample.options.mode.cards"),
        ),
    ),
    ClubOption(
        key="sample.note",
        kind=OptionKind.TEXT,
        default="",
        label_key="sample.options.note.label",
        hint_key="sample.options.note.hint",
        affects=("all",),
        group=GROUP,
        order=40,
        max_length=20,
    ),
]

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
    extensions={CLUB_OPTION_EXTENSION_POINT: OPTIONS},
    audiences=("coach",),
)
