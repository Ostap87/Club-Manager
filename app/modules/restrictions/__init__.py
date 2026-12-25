"""Restrictions module: an athlete's injury or other restriction with an end date. Not a
medical record: a flag the coach sees on the profile, on the attendance sheet and when
picking a team, so an injured athlete is not entered for a tournament by mistake."""

from pathlib import Path

from app.core.audit.labels import AUDIT_ENTITY_EXTENSION_POINT
from app.core.modules.registry import DashboardWidget, HomeFact, ModuleSpec
from app.core.rbac.permissions import Resource
from app.core.trash import TRASH_EXTENSION_POINT
from app.core.web.release import APIRouter
from app.modules.athletes.extensions import (
    EXPECTED,
    FLAGS,
    HEADER_BADGES,
    PORTAL_CARD,
    PROFILE_SECTION,
    ExpectedSource,
    FlagProvider,
    HeaderBadgeProvider,
    ProfileSection,
)
from app.modules.athletes.records import RecordChangeHandler
from app.modules.restrictions.audit import ENTITIES as AUDIT_ENTITIES
from app.modules.restrictions.portal import CARD as PORTAL
from app.modules.restrictions.router import (
    api,
    home_restricted,
    web,
    widget_context,
)
from app.modules.restrictions.seed import seed
from app.modules.restrictions.service import (
    RESTRICTION,
    expected_since,
    header_badges,
    level_label,
    list_flags,
    not_training,
    restriction_service,
)
from app.modules.restrictions.summary import context as summary_context
from app.modules.restrictions.summary import summary as block_summary
from app.modules.restrictions.trash import KINDS as TRASH_KINDS

api_router = APIRouter()
api_router.include_router(api)

module = ModuleSpec(
    name="restrictions",
    label_key="module.restrictions",
    package_dir=Path(__file__).parent,
    resources=[Resource(RESTRICTION, "perm.athlete.restriction", "restrictions")],
    widgets=[
        DashboardWidget(
            key="restrictions_active",
            label_key="restrictions.widget.title",
            template="restrictions/_widget.html",
            context=widget_context,
            permission=f"{RESTRICTION}.read",
            order=25,
        )
    ],
    home_facts=[
        HomeFact(
            "restricted",
            "restrictions.home.today",
            items=home_restricted,
            permission=f"{RESTRICTION}.read",
            widget="restrictions_active",
            icon="heart",
            tone="warning",
            order=20,
        )
    ],
    api_router=api_router,
    web_router=web,
    models="app.modules.restrictions.models",
    depends_on=["athletes"],
    seed=seed,
    extensions={
        AUDIT_ENTITY_EXTENSION_POINT: AUDIT_ENTITIES,
        TRASH_EXTENSION_POINT: TRASH_KINDS,
        PORTAL_CARD: [PORTAL],
        "change.handler": [
            RecordChangeHandler(
                restriction_service,
                "restriction",
                "restrictions.entity.restriction",
                "restrictions.field",
                "restrictions",
                {"level": level_label},
            )
        ],
        PROFILE_SECTION: [
            ProfileSection(
                key="restrictions",
                tab="health",
                label_key="restrictions.section",
                template="restrictions/_section.html",
                context=summary_context,
                resource=RESTRICTION,
                icon="alert",
                order=20,
                summary=block_summary,
            )
        ],
        HEADER_BADGES: [HeaderBadgeProvider(RESTRICTION, header_badges)],
        FLAGS: [FlagProvider(RESTRICTION, list_flags, holds=not_training)],
        EXPECTED: [ExpectedSource(expected_since)],
    },
    audiences=("coach", "athlete"),
    area="athletes",
)
