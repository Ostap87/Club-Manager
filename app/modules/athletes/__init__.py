"""Athletes module: roster, profile, disciplines, weight history, change requests."""

from pathlib import Path

from fastapi import APIRouter

from app.core.modules.registry import AdminTab, DashboardWidget, ModuleSpec, NavItem
from app.core.rbac.permissions import Resource
from app.modules.athletes import widgets
from app.modules.athletes.handlers import AthleteChangeHandler, WeightChangeHandler
from app.modules.athletes.reports import DATASET
from app.modules.athletes.router import api, api_disciplines, api_member_clubs, web
from app.modules.athletes.seed import seed
from app.modules.athletes.service import CONTACTS, CORE, DOCUMENTS, IDENTITY, NOTES, WEIGHT

api_router = APIRouter()
api_router.include_router(api)
api_router.include_router(api_disciplines)
api_router.include_router(api_member_clubs)

module = ModuleSpec(
    name="athletes",
    label_key="module.athletes",
    package_dir=Path(__file__).parent,
    resources=[
        Resource(CORE, "perm.athlete.core", "athletes", exportable=True),
        Resource(CONTACTS, "perm.athlete.contacts", "athletes"),
        Resource(WEIGHT, "perm.athlete.weight", "athletes"),
        Resource(NOTES, "perm.athlete.notes", "athletes"),
        Resource(DOCUMENTS, "perm.athlete.documents", "athletes"),
        Resource(IDENTITY, "perm.athlete.identity", "athletes"),
    ],
    nav=[NavItem("nav.athletes", "/athletes", "users", permission=f"{CORE}.read", order=10)],
    widgets=[
        DashboardWidget(
            key="athletes_roster",
            template="athletes/_widget_roster.html",
            context=widgets.roster,
            permission=f"{CORE}.read",
            order=10,
        ),
        DashboardWidget(
            key="athletes_attention",
            template="athletes/_widget_attention.html",
            context=widgets.attention,
            permission=f"{CORE}.read",
            order=20,
        ),
    ],
    admin_tabs=[
        AdminTab("member_clubs", "athletes.clubs.title", "/admin/member-clubs", "shield", 45),
        AdminTab("disciplines", "athletes.disciplines.title", "/admin/disciplines", "tag", 50),
    ],
    api_router=api_router,
    web_router=web,
    models="app.modules.athletes.models",
    seed=seed,
    extensions={
        "change.handler": [AthleteChangeHandler(), WeightChangeHandler()],
        "report.dataset": [DATASET],
    },
)
