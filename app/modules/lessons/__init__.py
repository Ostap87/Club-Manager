"""Lessons module: video lessons as links to YouTube or Google Drive, put into sections
and addressed to the cabinets (everybody, a member club or a training group). Nothing is
uploaded and nothing is loaded from Google until the person opens a link."""

from pathlib import Path

from app.core.audit.labels import AUDIT_ENTITY_EXTENSION_POINT
from app.core.models import STAFF_ROLES
from app.core.modules.registry import ModuleSpec, NavItem
from app.core.rbac.permissions import Resource
from app.core.trash import TRASH_EXTENSION_POINT
from app.modules.athletes.extensions import PORTAL_CARD, PortalCard
from app.modules.lessons.audit import ENTITIES as AUDIT_ENTITIES
from app.modules.lessons.router import api, portal_card, web
from app.modules.lessons.seed import seed
from app.modules.lessons.service import LESSON
from app.modules.lessons.tours import TOURS
from app.modules.lessons.trash import KINDS as TRASH_KINDS

module = ModuleSpec(
    name="lessons",
    label_key="module.lessons",
    package_dir=Path(__file__).parent,
    tours=list(TOURS),
    resources=[Resource(LESSON, "perm.lesson", "lessons", supports_propose=False)],
    nav=[
        NavItem(
            "nav.lessons",
            "/lessons",
            "video",
            permission=f"{LESSON}.read",
            order=29,
            group="training",
            roles=STAFF_ROLES,
            paths=("/api/v1/lesson-sections",),
        ),
        NavItem(
            "nav.my_lessons",
            "/my/lessons",
            "video",
            order=6,
            hideable=False,
            section=False,
            roles=("athlete",),
        ),
    ],
    api_router=api,
    web_router=web,
    models="app.modules.lessons.models",
    depends_on=["athletes", "portal"],
    seed=seed,
    extensions={
        AUDIT_ENTITY_EXTENSION_POINT: AUDIT_ENTITIES,
        TRASH_EXTENSION_POINT: TRASH_KINDS,
        PORTAL_CARD: [
            PortalCard(
                key="lessons",
                label_key="lessons.portal.title",
                template="lessons/_portal.html",
                context=portal_card,
                icon="video",
                order=15,
            )
        ],
    },
    audiences=("coach", "athlete"),
)
