"""Dashboard module: renders widgets contributed by all enabled modules."""

from pathlib import Path

from app.core.modules.registry import DashboardWidget, ModuleSpec, NavItem
from app.modules.dashboard import widgets
from app.modules.dashboard.router import web

module = ModuleSpec(
    name="dashboard",
    label_key="module.dashboard",
    package_dir=Path(__file__).parent,
    nav=[NavItem("nav.dashboard", "/", "home", order=0)],
    web_router=web,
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
            template="dashboard/_recent_changes.html",
            context=widgets.recent_changes,
            admin_only=True,
            order=900,
            width=2,
        ),
        DashboardWidget(
            key="team",
            template="dashboard/_team.html",
            context=widgets.team,
            admin_only=True,
            order=910,
        ),
        DashboardWidget(
            key="last_backup",
            template="dashboard/_backup.html",
            context=widgets.last_backup,
            admin_only=True,
            order=920,
        ),
    ],
)
