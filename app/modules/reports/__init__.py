"""Reports module: ad-hoc report builder over datasets contributed by other modules."""

from pathlib import Path

from app.core.modules.registry import ModuleSpec, NavItem
from app.core.rbac.permissions import Resource
from app.modules.reports.router import RESOURCE, api, web

module = ModuleSpec(
    name="reports",
    label_key="module.reports",
    package_dir=Path(__file__).parent,
    resources=[
        Resource(
            RESOURCE,
            "perm.report",
            "reports",
            supports_propose=False,
            exportable=True,
            level_labels=(("read", "reports.level.read"), ("write", "reports.level.write")),
        )
    ],
    nav=[
        NavItem(
            "nav.reports",
            "/reports",
            "table",
            permission=f"{RESOURCE}.read",
            order=80,
            group="data",
        )
    ],
    api_router=api,
    web_router=web,
    models="app.modules.reports.models",
)
