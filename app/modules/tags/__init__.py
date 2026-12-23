"""Tags module («Мітки»): short words the club marks its athletes with, to find them in
the list and to act on them together (the bulk action «Додати мітку»)."""

from pathlib import Path

from app.core.audit.labels import AUDIT_ENTITY_EXTENSION_POINT
from app.core.modules.registry import AdminTab, ModuleSpec
from app.core.rbac.permissions import Resource
from app.core.trash import TRASH_EXTENSION_POINT
from app.modules.athletes.extensions import BULK_ACTIONS, PROFILE_SECTION, ProfileSection
from app.modules.tags.audit import ENTITIES as AUDIT_ENTITIES
from app.modules.tags.bulk import TagAction
from app.modules.tags.reports import EXTENSION
from app.modules.tags.router import api, block_summary, profile_context, web
from app.modules.tags.seed import seed
from app.modules.tags.service import TAG
from app.modules.tags.trash import KINDS as TRASH_KINDS

module = ModuleSpec(
    name="tags",
    label_key="module.tags",
    package_dir=Path(__file__).parent,
    resources=[Resource(TAG, "perm.athlete.tag", "tags")],
    admin_tabs=[
        AdminTab(
            "tags",
            "tags.title",
            "/admin/tags",
            "tag",
            54,
            lead_key="tags.lead",
            affects=("admins", "coaches"),
        )
    ],
    api_router=api,
    web_router=web,
    models="app.modules.tags.models",
    depends_on=["athletes"],
    seed=seed,
    extensions={
        AUDIT_ENTITY_EXTENSION_POINT: AUDIT_ENTITIES,
        TRASH_EXTENSION_POINT: TRASH_KINDS,
        "report.extension": [EXTENSION],
        BULK_ACTIONS: [TagAction()],
        PROFILE_SECTION: [
            ProfileSection(
                key="tags",
                tab="overview",
                label_key="tags.title",
                template="tags/_section.html",
                context=profile_context,
                resource=TAG,
                icon="tag",
                order=80,
                summary=block_summary,
            )
        ],
    },
    audiences=("coach",),
    area="athletes",
)
