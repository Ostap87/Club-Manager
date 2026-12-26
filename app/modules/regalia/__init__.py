"""Regalia module: BJJ belts with stripes, sport ranks (grappling, pankration, MMA) and
titles. Every promotion is a separate record; the current rank is derived from history."""

from pathlib import Path

from app.core.audit.labels import AUDIT_ENTITY_EXTENSION_POINT
from app.core.modules.registry import ModuleSpec, NavItem
from app.core.rbac.permissions import Resource
from app.core.trash import TRASH_EXTENSION_POINT
from app.core.web.release import APIRouter
from app.modules.athletes.extensions import (
    PORTAL_CARD,
    HeaderBadgeProvider,
    ProfileSection,
    TimelineProvider,
)
from app.modules.regalia.audit import ENTITIES as AUDIT_ENTITIES
from app.modules.regalia.exchange import HANDLER as EXCHANGE_HANDLER
from app.modules.regalia.grading_routes import api as grading_api
from app.modules.regalia.grading_routes import web as grading_web
from app.modules.regalia.portal import CARD as PORTAL
from app.modules.regalia.progress import PROGRESS_BLOCK
from app.modules.regalia.reports import EXTENSION
from app.modules.regalia.reports import KINDS as REPORT_KINDS
from app.modules.regalia.router import (
    api,
    header_badges,
    timeline,
    web,
)
from app.modules.regalia.seed import seed
from app.modules.regalia.service import (
    REGALIA,
    award_service,
    discipline_label,
    kind_label,
    rank_label,
    title_service,
)
from app.modules.regalia.sheet import SHEET
from app.modules.regalia.summary import (
    achievements_summary,
    level_context,
    level_summary,
    titles_context,
)
from app.modules.regalia.trash import KINDS as TRASH_KINDS
from app.modules.sport.service import SavedRecordChangeHandler, federation_label

api_router = APIRouter()
api_router.include_router(api)
api_router.include_router(grading_api)
web_router = APIRouter()
web_router.include_router(web)
web_router.include_router(grading_web)

module = ModuleSpec(
    name="regalia",
    label_key="module.regalia",
    package_dir=Path(__file__).parent,
    resources=[Resource(REGALIA, "perm.athlete.regalia", "regalia", exportable=True)],
    nav=[
        NavItem(
            "nav.grading",
            "/grading",
            "star",
            permission=f"{REGALIA}.read",
            order=32,
            group="athletes",
            section=False,  # belts stay on the profile when this list is hidden
        )
    ],
    api_router=api_router,
    web_router=web_router,
    models="app.modules.regalia.models",
    depends_on=["athletes", "sport"],
    seed=seed,
    extensions={
        AUDIT_ENTITY_EXTENSION_POINT: AUDIT_ENTITIES,
        TRASH_EXTENSION_POINT: TRASH_KINDS,
        PORTAL_CARD: [PORTAL],
        "athlete.sheet_section": [SHEET],
        "change.handler": [
            SavedRecordChangeHandler(
                award_service,
                "rank_award",
                "regalia.entity.rank_award",
                "regalia.field",
                "regalia",
                {
                    "rank_id": rank_label,
                    "discipline_id": discipline_label,
                    "federation_id": federation_label,
                },
            ),
            SavedRecordChangeHandler(
                title_service,
                "athlete_title",
                "regalia.entity.athlete_title",
                "regalia.field",
                "achievements",
                {"kind": kind_label, "discipline_id": discipline_label},
            ),
        ],
        "report.extension": [EXTENSION],
        "report.kind": REPORT_KINDS,
        "exchange.field_handler": [EXCHANGE_HANDLER],
        "athlete.profile_section": [
            ProfileSection(
                key="regalia",
                tab="sport",
                label_key="regalia.section",
                template="regalia/_level.html",
                context=level_context,
                resource=REGALIA,
                icon="star",
                order=30,
                summary=level_summary,
            ),
            ProfileSection(
                key="achievements",
                tab="sport",
                label_key="regalia.titles",
                template="regalia/_achievements.html",
                context=titles_context,
                resource=REGALIA,
                icon="trophy",
                order=40,
                default_open=False,
                summary=achievements_summary,
            ),
        ],
        "athlete.header_badges": [HeaderBadgeProvider(REGALIA, header_badges)],
        "athlete.progress": [PROGRESS_BLOCK],
        "athlete.timeline": [TimelineProvider(REGALIA, timeline, "rank", progress=True)],
    },
    audiences=("coach", "athlete"),
    requires=("sport",),
)
