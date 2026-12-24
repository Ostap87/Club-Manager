"""Module spec of ``exchange`` (imported lazily from the package ``__init__``)."""

from __future__ import annotations

from pathlib import Path

from sqlalchemy.orm import Session

from app.core.audit.labels import AUDIT_ENTITY_EXTENSION_POINT
from app.core.context import Actor
from app.core.modules.registry import AdminTab, ModuleSpec, NavItem
from app.core.rbac.permissions import Resource
from app.core.rbac.service import PermissionService
from app.modules.exchange.audit import ENTITIES as AUDIT_ENTITIES
from app.modules.exchange.router import api, web
from app.modules.exchange.service import RESOURCE


def _useful(_db: Session, _actor: Actor, perms: PermissionService, _access: object) -> bool:
    """Neither export nor import: the page would only say that there is no right."""
    return perms.can(f"{RESOURCE}.export") or perms.can(f"{RESOURCE}.create")


module = ModuleSpec(
    name="exchange",
    label_key="module.exchange",
    package_dir=Path(__file__).parent,
    depends_on=["athletes"],
    resources=[
        Resource(
            RESOURCE,
            "perm.exchange",
            "exchange",
            supports_propose=False,
            exportable=True,
            level_labels=(
                ("read", "exchange.level.read"),
                ("write", "exchange.level.write"),
            ),
        )
    ],
    nav=[
        NavItem(
            "nav.exchange",
            "/exchange",
            "package",
            permission=f"{RESOURCE}.read",
            order=90,
            group="data",
            useful=_useful,
        )
    ],
    admin_tabs=[
        AdminTab(
            "exchange",
            "exchange.admin.title",
            "/admin/exchange",
            "package",
            86,
            "data",
            lead_key="exchange.admin.lead",
            affects=("admins", "coaches"),
            affects_note_key="exchange.admin.affects_note",
        )
    ],
    api_router=api,
    web_router=web,
    models="app.modules.exchange.models",
    audiences=("coach",),
    extensions={AUDIT_ENTITY_EXTENSION_POINT: AUDIT_ENTITIES},
)
