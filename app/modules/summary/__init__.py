"""Monthly summary («Підсумок місяця»): one page with the month's figures of the club
(athletes, attendance, money and what other modules add through ``summary.section``),
compared with the month before, and a letter of them on the 1st of each month."""

from pathlib import Path

from app.core.audit.labels import AUDIT_ENTITY_EXTENSION_POINT
from app.core.audit.retention import AUDIT_KEEP_EXTENSION_POINT
from app.core.jobs import JOB_EXTENSION_POINT
from app.core.models import STAFF_ROLES
from app.core.modules.registry import HomeAction, ModuleSpec, NavItem
from app.core.options import CLUB_OPTION_EXTENSION_POINT
from app.core.rbac.permissions import Resource
from app.modules.summary.audit import ENTITIES as AUDIT_ENTITIES
from app.modules.summary.extensions import SUMMARY_SECTION
from app.modules.summary.jobs import JOBS
from app.modules.summary.options import OPTIONS
from app.modules.summary.router import api, web
from app.modules.summary.sections import AUDIT_KEEP, SECTIONS
from app.modules.summary.service import MODULE, SUMMARY

module = ModuleSpec(
    name=MODULE,
    label_key="module.summary",
    package_dir=Path(__file__).parent,
    resources=[
        Resource(
            SUMMARY,
            "perm.summary",
            MODULE,
            # Nothing on the page can be changed: only "none" and "read".
            read_only=True,
            level_labels=(("read", "summary.level.read"),),
        )
    ],
    nav=[
        NavItem(
            "nav.summary",
            "/summary",
            "chart",
            permission=f"{SUMMARY}.read",
            order=45,
            group="data",
            roles=STAFF_ROLES,
        )
    ],
    home_actions=[
        HomeAction(
            "summary.home.action",
            "/summary",
            "chart",
            f"{SUMMARY}.read",
            order=90,
            caption_key="summary.home.caption",
        )
    ],
    api_router=api,
    web_router=web,
    depends_on=["athletes"],
    extensions={
        AUDIT_ENTITY_EXTENSION_POINT: AUDIT_ENTITIES,
        AUDIT_KEEP_EXTENSION_POINT: [AUDIT_KEEP],
        SUMMARY_SECTION: SECTIONS,
        CLUB_OPTION_EXTENSION_POINT: OPTIONS,
        JOB_EXTENSION_POINT: JOBS,
    },
    audiences=("coach",),
)
