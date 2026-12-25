"""Teams module: competition trips — who goes to a tournament (roster and reserves), who
accompanies them, the travel plan, a CSV export and a printable A4 sheet."""

from pathlib import Path

from app.core.audit.labels import AUDIT_ENTITY_EXTENSION_POINT
from app.core.modules.registry import DashboardWidget, ModuleSpec, NavItem
from app.core.rbac.permissions import Resource
from app.core.trash import TRASH_EXTENSION_POINT
from app.core.web.release import APIRouter
from app.modules.athletes.extensions import ProfileSection
from app.modules.competitions.extensions import TournamentSection
from app.modules.teams.audit import ENTITIES as AUDIT_ENTITIES
from app.modules.teams.changes import TeamChangeHandler, TeamMemberChangeHandler
from app.modules.teams.router import api, profile_context, tournament_context, upcoming_widget, web
from app.modules.teams.seed import seed
from app.modules.teams.service import TEAM
from app.modules.teams.summary import summary as block_summary
from app.modules.teams.trash import KINDS as TRASH_KINDS

api_router = APIRouter()
api_router.include_router(api)

module = ModuleSpec(
    name="teams",
    label_key="module.teams",
    package_dir=Path(__file__).parent,
    resources=[Resource(TEAM, "perm.team", "teams", exportable=True)],
    nav=[
        NavItem(
            "nav.teams",
            "/teams",
            "bus",
            f"{TEAM}.read",
            order=42,
            group="competitions",
            child_label_key="nav.teams.short",
        )
    ],
    widgets=[
        DashboardWidget(
            key="upcoming_trips",
            default_on=False,
            label_key="teams.widget.title",
            template="teams/_widget.html",
            context=upcoming_widget,
            permission=f"{TEAM}.read",
            order=42,
        )
    ],
    api_router=api_router,
    web_router=web,
    models="app.modules.teams.models",
    depends_on=["athletes", "sport", "competitions"],
    seed=seed,
    extensions={
        AUDIT_ENTITY_EXTENSION_POINT: AUDIT_ENTITIES,
        TRASH_EXTENSION_POINT: TRASH_KINDS,
        "change.handler": [TeamChangeHandler(), TeamMemberChangeHandler()],
        "athlete.profile_section": [
            ProfileSection(
                key="teams",
                tab="competitions",
                label_key="teams.section.profile",
                template="teams/_profile.html",
                context=profile_context,
                resource=TEAM,
                icon="bus",
                order=20,
                summary=block_summary,
            )
        ],
        "tournament.section": [
            TournamentSection(
                key="teams",
                label_key="teams.section.tournament",
                template="teams/_tournament.html",
                context=tournament_context,
                resource=TEAM,
                icon="bus",
                order=10,
            )
        ],
    },
    audiences=("coach",),
    requires=("competitions",),
)
