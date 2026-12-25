"""Equipment module: the things the club lends to its athletes, who has them, until when
and with what deposit, and their return."""

from pathlib import Path

from app.core.attention import ATTENTION_EXTENSION_POINT
from app.core.audit.labels import AUDIT_ENTITY_EXTENSION_POINT
from app.core.modules.registry import ModuleSpec, NavItem
from app.core.rbac.permissions import Resource
from app.core.retention import KEEP_EXTENSION_POINT
from app.core.trash import TRASH_EXTENSION_POINT
from app.modules.athletes.extensions import (
    ATHLETE_FILES,
    PORTAL_CARD,
    PROFILE_SECTION,
    TIMELINE,
    ProfileSection,
    TimelineProvider,
)
from app.modules.equipment.attention import SOURCES as ATTENTION_SOURCES
from app.modules.equipment.audit import ENTITIES as AUDIT_ENTITIES
from app.modules.equipment.files import FILES
from app.modules.equipment.history import entries as history
from app.modules.equipment.portal import CARD as PORTAL
from app.modules.equipment.profile import context as profile_context
from app.modules.equipment.profile import summary as profile_summary
from app.modules.equipment.retention import KEEP as RETENTION_KEEP
from app.modules.equipment.router import api, web
from app.modules.equipment.seed import seed
from app.modules.equipment.service import ISSUE, ITEM
from app.modules.equipment.trash import KINDS as TRASH_KINDS

module = ModuleSpec(
    name="equipment",
    label_key="module.equipment",
    package_dir=Path(__file__).parent,
    resources=[
        Resource(ITEM, "perm.equipment.item", "equipment", supports_propose=False),
        Resource(ISSUE, "perm.equipment.issue", "equipment", supports_propose=False),
    ],
    nav=[NavItem("nav.equipment", "/equipment", "archive", f"{ITEM}.read", order=58, group="club")],
    api_router=api,
    web_router=web,
    models="app.modules.equipment.models",
    depends_on=["athletes"],
    seed=seed,
    extensions={
        TIMELINE: [TimelineProvider(ISSUE, history, "equipment")],
        ATTENTION_EXTENSION_POINT: ATTENTION_SOURCES,
        AUDIT_ENTITY_EXTENSION_POINT: AUDIT_ENTITIES,
        TRASH_EXTENSION_POINT: TRASH_KINDS,
        KEEP_EXTENSION_POINT: RETENTION_KEEP,
        PORTAL_CARD: [PORTAL],
        ATHLETE_FILES: [FILES],
        PROFILE_SECTION: [
            ProfileSection(
                key="equipment",
                tab="overview",
                label_key="equipment.section",
                template="equipment/_section.html",
                context=profile_context,
                resource=ISSUE,
                icon="archive",
                order=60,
                default_open=False,
                summary=profile_summary,
            )
        ],
    },
    audiences=("coach", "athlete"),
)
