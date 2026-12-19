"""Dashboard module: renders widgets contributed by all enabled modules."""

from pathlib import Path

from app.core.audit.labels import AUDIT_ENTITY_EXTENSION_POINT
from app.core.models import STAFF_ROLES
from app.core.modules.registry import DashboardWidget, ModuleSpec, NavItem
from app.modules.dashboard import widgets
from app.modules.dashboard.audit import ENTITIES as AUDIT_ENTITIES
from app.modules.dashboard.router import api, web
from app.modules.dashboard.tours import TOURS

module = ModuleSpec(
    tours=list(TOURS),
    name="dashboard",
    label_key="module.dashboard",
    package_dir=Path(__file__).parent,
    nav=[NavItem("nav.dashboard", "/", "home", order=0, roles=STAFF_ROLES)],
    web_router=web,
    api_router=api,
    toggleable=False,
    widgets=[
        DashboardWidget(
            key="first_steps",
            template="dashboard/_first_steps.html",
            context=widgets.first_steps,
            admin_only=True,
            order=-100,
            width=3,
        ),
        DashboardWidget(
            key="recent_changes",
            pick_label_key="dashboard.recent_changes",
            default_on=False,
            template="dashboard/_recent_changes.html",
            context=widgets.recent_changes,
            admin_only=True,
            admin_right="admin.audit",
            order=900,
            width=2,
        ),
        DashboardWidget(
            key="team",
            pick_label_key="dashboard.team",
            default_on=False,
            template="dashboard/_team.html",
            context=widgets.team,
            admin_only=True,
            order=910,
        ),
        DashboardWidget(
            key="last_backup",
            pick_label_key="dashboard.last_backup",
            default_on=False,
            template="dashboard/_backup.html",
            context=widgets.last_backup,
            admin_only=True,
            order=920,
        ),
    ],
    audiences=(),
    area="service",
    extensions={AUDIT_ENTITY_EXTENSION_POINT: AUDIT_ENTITIES},
)
