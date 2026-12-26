"""Competitions module: tournaments (events), registrations of athletes, competition
results with medals and fight records, results overview and medal charts."""

from pathlib import Path

from app.core.attention import ATTENTION_EXTENSION_POINT
from app.core.audit.labels import AUDIT_ENTITY_EXTENSION_POINT
from app.core.modules.registry import DashboardWidget, HomeFact, ModuleSpec, NavItem
from app.core.rbac.permissions import Resource
from app.core.search import SEARCH_EXTENSION_POINT
from app.core.trash import TRASH_EXTENSION_POINT
from app.core.web.release import APIRouter
from app.modules.athletes.extensions import PORTAL_CARD, ProfileSection, TimelineProvider
from app.modules.athletes.records import RecordChangeHandler
from app.modules.competitions.attention import SOURCES as ATTENTION_SOURCES
from app.modules.competitions.audit import ENTITIES as AUDIT_ENTITIES
from app.modules.competitions.cabinet_router import api as cabinet_api
from app.modules.competitions.cabinet_router import web as cabinet_web
from app.modules.competitions.history import registrations
from app.modules.competitions.portal import CARDS as PORTAL
from app.modules.competitions.progress import PROGRESS_BLOCK
from app.modules.competitions.reports import EXTENSION
from app.modules.competitions.reports import KINDS as REPORT_KINDS
from app.modules.competitions.requests_router import api as requests_api
from app.modules.competitions.requests_router import web as requests_web
from app.modules.competitions.router import (
    api,
    home_overweight,
    home_tournaments,
    timeline,
    upcoming_widget,
    web,
    weight_widget,
)
from app.modules.competitions.search import SEARCH
from app.modules.competitions.seed import seed
from app.modules.competitions.service import (
    RESULTS,
    TOURNAMENT,
    discipline_label,
    place_label,
    rank_label,
    registration_service,
    result_service,
    status_label,
    tournament_label,
)
from app.modules.competitions.sheet import SHEET
from app.modules.competitions.summary import (
    registrations_context,
    registrations_summary,
    results_context,
    results_summary,
)
from app.modules.competitions.tours import TOURS
from app.modules.competitions.trash import KINDS as TRASH_KINDS

api_router = APIRouter()
api_router.include_router(api)
api_router.include_router(cabinet_api)
api_router.include_router(requests_api)
web_router = APIRouter()
web_router.include_router(web)
web_router.include_router(cabinet_web)
web_router.include_router(requests_web)

module = ModuleSpec(
    tours=list(TOURS),
    name="competitions",
    label_key="module.competitions",
    package_dir=Path(__file__).parent,
    resources=[
        Resource(TOURNAMENT, "perm.tournament", "competitions", supports_propose=False),
        Resource(RESULTS, "perm.athlete.results", "competitions", exportable=True),
    ],
    nav=[
        NavItem(
            "nav.tournaments",
            "/tournaments",
            "calendar",
            f"{TOURNAMENT}.read",
            order=40,
            group="competitions",
            paths=("/api/v1/tournament-requests",),
        ),
        NavItem(
            "nav.results", "/results", "trophy", f"{RESULTS}.read", order=45, group="competitions"
        ),
    ],
    widgets=[
        DashboardWidget(
            key="upcoming_tournaments",
            label_key="competitions.widget.upcoming",
            template="competitions/_widget_upcoming.html",
            context=upcoming_widget,
            permission=f"{TOURNAMENT}.read",
            order=40,
        ),
        DashboardWidget(
            key="weight_control",
            label_key="competitions.widget.weight",
            template="competitions/_widget_weight.html",
            context=weight_widget,
            permission=f"{RESULTS}.read",
            order=41,
        ),
    ],
    home_facts=[
        HomeFact(
            "tournaments_week",
            "competitions.home.week",
            href="/tournaments",
            items=home_tournaments,
            permission=f"{TOURNAMENT}.read",
            widget="upcoming_tournaments",
            icon="trophy",
            order=40,
        ),
        HomeFact(
            "overweight",
            "competitions.home.overweight",
            items=home_overweight,
            permission=f"{RESULTS}.read",
            widget="weight_control",
            icon="scale",
            tone="danger",
            order=50,
        ),
    ],
    api_router=api_router,
    web_router=web_router,
    models="app.modules.competitions.models",
    depends_on=["athletes", "sport", "portal"],
    seed=seed,
    extensions={
        AUDIT_ENTITY_EXTENSION_POINT: AUDIT_ENTITIES,
        ATTENTION_EXTENSION_POINT: ATTENTION_SOURCES,
        TRASH_EXTENSION_POINT: TRASH_KINDS,
        PORTAL_CARD: PORTAL,
        SEARCH_EXTENSION_POINT: SEARCH,
        "athlete.sheet_section": [SHEET],
        "change.handler": [
            RecordChangeHandler(
                result_service,
                "competition_result",
                "competitions.entity.competition_result",
                "competitions.field",
                "results",
                {
                    "tournament_id": tournament_label,
                    "discipline_id": discipline_label,
                    "rank_id": rank_label,
                    "place": place_label,
                },
            ),
            RecordChangeHandler(
                registration_service,
                "tournament_registration",
                "competitions.entity.tournament_registration",
                "competitions.field",
                "registrations",
                {
                    "tournament_id": tournament_label,
                    "discipline_id": discipline_label,
                    "status": status_label,
                },
            ),
        ],
        "report.extension": [EXTENSION],
        "report.kind": REPORT_KINDS,
        "athlete.profile_section": [
            # Registrations first: the two blocks share one profile context (summary.py).
            ProfileSection(
                key="registrations",
                tab="competitions",
                label_key="competitions.section",
                template="competitions/_registrations.html",
                context=registrations_context,
                resource=RESULTS,
                icon="calendar",
                order=10,
                summary=registrations_summary,
            ),
            ProfileSection(
                key="results",
                tab="competitions",
                label_key="competitions.block.results",
                template="competitions/_results.html",
                context=results_context,
                resource=RESULTS,
                icon="trophy",
                order=30,
                summary=results_summary,
            ),
        ],
        "athlete.progress": [PROGRESS_BLOCK],
        "athlete.timeline": [
            TimelineProvider(RESULTS, timeline, "competition", progress=True),
            TimelineProvider(RESULTS, registrations, "competition"),
        ],
    },
    audiences=("coach", "athlete"),
    requires=("sport",),
)
