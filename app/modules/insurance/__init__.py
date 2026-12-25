"""Insurance module: athletes' insurance policies (annual or bought for one competition),
policy scans, expiry status, a warning when an athlete is registered for a tournament
without cover, and an expiry widget on the dashboard."""

from pathlib import Path

from app.core.attention import ATTENTION_EXTENSION_POINT
from app.core.audit.labels import AUDIT_ENTITY_EXTENSION_POINT
from app.core.modules.registry import DashboardWidget, ModuleSpec, NavItem
from app.core.rbac.permissions import Resource
from app.core.retention import RETENTION_EXTENSION_POINT
from app.core.trash import TRASH_EXTENSION_POINT
from app.core.web.release import APIRouter
from app.modules.athletes.extensions import (
    ATHLETE_FILES,
    PORTAL_CARD,
    TIMELINE,
    ProfileSection,
    TimelineProvider,
)
from app.modules.athletes.records import RecordChangeHandler
from app.modules.competitions.service import RegistrationCheck
from app.modules.insurance.attention import SOURCES as ATTENTION_SOURCES
from app.modules.insurance.audit import ENTITIES as AUDIT_ENTITIES
from app.modules.insurance.exchange import HANDLER as EXCHANGE_HANDLER
from app.modules.insurance.files import FILES
from app.modules.insurance.history import entries as history
from app.modules.insurance.portal import CARD as PORTAL
from app.modules.insurance.reports import EXTENSION
from app.modules.insurance.reports import KINDS as REPORT_KINDS
from app.modules.insurance.retention import KINDS as RETENTION_KINDS
from app.modules.insurance.router import api, expiry_widget, web
from app.modules.insurance.seed import seed
from app.modules.insurance.service import (
    INSURANCE,
    insurance_service,
    registration_check,
    tournament_label,
)
from app.modules.insurance.sheet import SHEET
from app.modules.insurance.summary import context as summary_context
from app.modules.insurance.summary import summary as block_summary
from app.modules.insurance.trash import KINDS as TRASH_KINDS
from app.modules.insurance.uploads_router import api as uploads_api
from app.modules.insurance.uploads_router import web as uploads_web

api_router = APIRouter()
api_router.include_router(api)
api_router.include_router(uploads_api)
web_router = APIRouter()
web_router.include_router(web)
web_router.include_router(uploads_web)

module = ModuleSpec(
    name="insurance",
    label_key="module.insurance",
    package_dir=Path(__file__).parent,
    resources=[Resource(INSURANCE, "perm.athlete.insurance", "insurance", exportable=True)],
    nav=[
        NavItem(
            "nav.insurance", "/insurance", "shield", f"{INSURANCE}.read", order=65, group="athletes"
        )
    ],
    widgets=[
        DashboardWidget(
            key="insurance_expiry",
            default_on=False,
            label_key="insurance.widget.title",
            template="insurance/_widget.html",
            context=expiry_widget,
            permission=f"{INSURANCE}.read",
            order=55,
        )
    ],
    api_router=api_router,
    web_router=web_router,
    models="app.modules.insurance.models",
    depends_on=["athletes", "competitions", "portal"],
    seed=seed,
    extensions={
        TIMELINE: [TimelineProvider(INSURANCE, history, "document")],
        AUDIT_ENTITY_EXTENSION_POINT: AUDIT_ENTITIES,
        ATTENTION_EXTENSION_POINT: ATTENTION_SOURCES,
        TRASH_EXTENSION_POINT: TRASH_KINDS,
        RETENTION_EXTENSION_POINT: RETENTION_KINDS,
        PORTAL_CARD: [PORTAL],
        ATHLETE_FILES: [FILES],
        "athlete.sheet_section": [SHEET],
        "change.handler": [
            RecordChangeHandler(
                insurance_service,
                "insurance_policy",
                "insurance.entity.insurance_policy",
                "insurance.field",
                "insurance",
                {"tournament_id": tournament_label},
            )
        ],
        "report.extension": [EXTENSION],
        "report.kind": REPORT_KINDS,
        "exchange.field_handler": [EXCHANGE_HANDLER],
        "athlete.profile_section": [
            ProfileSection(
                key="insurance",
                tab="health",
                label_key="insurance.section",
                template="insurance/_section.html",
                context=summary_context,
                resource=INSURANCE,
                icon="shield",
                order=40,
                default_open=False,
                summary=block_summary,
            )
        ],
        "tournament.registration_check": [RegistrationCheck(INSURANCE, registration_check)],
    },
    audiences=("coach", "athlete"),
)
