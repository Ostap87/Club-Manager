"""Medical module: athletes' medical certificates with scans, statuses and reminders."""

from pathlib import Path

from app.core.attention import ATTENTION_EXTENSION_POINT
from app.core.audit.labels import AUDIT_ENTITY_EXTENSION_POINT
from app.core.jobs import JOB_EXTENSION_POINT, ScheduledJob, session_job
from app.core.modules.registry import DashboardWidget, ModuleSpec, NavItem
from app.core.rbac.permissions import Resource
from app.core.retention import RETENTION_EXTENSION_POINT
from app.core.trash import TRASH_EXTENSION_POINT
from app.core.web.release import APIRouter
from app.modules.athletes.extensions import (
    ATHLETE_FILES,
    FLAGS,
    PORTAL_CARD,
    PROFILE_SECTION,
    SHEET_SECTION,
    TIMELINE,
    FlagProvider,
    ProfileSection,
    TimelineProvider,
)
from app.modules.medical import widgets
from app.modules.medical.attention import SOURCES as ATTENTION_SOURCES
from app.modules.medical.audit import ENTITIES as AUDIT_ENTITIES
from app.modules.medical.events import MedicalCertExpiring
from app.modules.medical.exchange import HANDLER as EXCHANGE_HANDLER
from app.modules.medical.files import FILES
from app.modules.medical.handlers import MedicalChangeHandler
from app.modules.medical.history import entries as history
from app.modules.medical.jobs import daily_check
from app.modules.medical.portal import CARD as PORTAL
from app.modules.medical.reports import EXTENSION
from app.modules.medical.reports import KINDS as REPORT_KINDS
from app.modules.medical.retention import KINDS as RETENTION_KINDS
from app.modules.medical.router import api, web
from app.modules.medical.seed import seed
from app.modules.medical.service import MEDICAL, today_flags
from app.modules.medical.sheet import SHEET
from app.modules.medical.summary import summary as block_summary
from app.modules.medical.trash import KINDS as TRASH_KINDS
from app.modules.medical.uploads_router import api as uploads_api
from app.modules.medical.uploads_router import web as uploads_web

api_router = APIRouter()
api_router.include_router(api)
api_router.include_router(uploads_api)
web_router = APIRouter()
web_router.include_router(web)
web_router.include_router(uploads_web)

__all__ = ["MedicalCertExpiring", "daily_check", "module"]

module = ModuleSpec(
    name="medical",
    label_key="module.medical",
    package_dir=Path(__file__).parent,
    depends_on=["athletes", "portal"],
    resources=[Resource(MEDICAL, "perm.medical", "medical")],
    nav=[
        NavItem(
            "nav.medical",
            "/medical",
            "heart",
            permission=f"{MEDICAL}.read",
            order=60,
            group="athletes",
        )
    ],
    widgets=[
        DashboardWidget(
            key="medical_overview",
            default_on=False,
            label_key="medical.widget.title",
            template="medical/_widget.html",
            context=widgets.overview,
            permission=f"{MEDICAL}.read",
            order=60,
        )
    ],
    api_router=api_router,
    web_router=web_router,
    models="app.modules.medical.models",
    seed=seed,
    extensions={
        TIMELINE: [
            TimelineProvider(MEDICAL, history, "document"),
        ],
        AUDIT_ENTITY_EXTENSION_POINT: AUDIT_ENTITIES,
        ATTENTION_EXTENSION_POINT: ATTENTION_SOURCES,
        TRASH_EXTENSION_POINT: TRASH_KINDS,
        RETENTION_EXTENSION_POINT: RETENTION_KINDS,
        PORTAL_CARD: [PORTAL],
        ATHLETE_FILES: [FILES],
        FLAGS: [FlagProvider(MEDICAL, today_flags, today_only=True)],
        JOB_EXTENSION_POINT: [
            ScheduledJob(
                "medical.daily_check",
                session_job(daily_check),
                {"hour": 6, "minute": 15},
                "Publish MedicalCertExpiring for certificates valid for 30 more days",
                min_interval_seconds=3600,
                same_day=True,
            )
        ],
        "change.handler": [MedicalChangeHandler()],
        "report.extension": [EXTENSION],
        "report.kind": REPORT_KINDS,
        "exchange.field_handler": [EXCHANGE_HANDLER],
        SHEET_SECTION: [SHEET],
        PROFILE_SECTION: [
            ProfileSection(
                key="medical",
                tab="health",
                label_key="medical.profile.title",
                template="medical/_profile.html",
                context=widgets.profile,
                resource=MEDICAL,
                icon="heart",
                order=30,
                default_open=False,
                summary=block_summary,
            )
        ],
    },
    audiences=("coach", "athlete"),
)
