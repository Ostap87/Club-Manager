"""Sport module: federations, rank scales, weight categories and athletes' federation
memberships with annual fees. Reference data is per club and editable by the admin."""

from pathlib import Path

from app.core.audit.labels import AUDIT_ENTITY_EXTENSION_POINT
from app.core.modules.registry import AdminTab, ModuleSpec
from app.core.rbac.permissions import Resource
from app.core.retention import KEEP_EXTENSION_POINT
from app.core.trash import TRASH_EXTENSION_POINT
from app.core.web.release import APIRouter
from app.modules.athletes.extensions import ProfileSection
from app.modules.sport.audit import ENTITIES as AUDIT_ENTITIES
from app.modules.sport.reports import EXTENSION
from app.modules.sport.reports import KINDS as REPORT_KINDS
from app.modules.sport.retention import KEEP as RETENTION_KEEP
from app.modules.sport.router import api, web
from app.modules.sport.seed import seed
from app.modules.sport.service import (
    MEMBERSHIP,
    REFERENCE,
    SavedRecordChangeHandler,
    category_label,
    discipline_label,
    federation_label,
    membership_service,
)
from app.modules.sport.sheet import SHEET
from app.modules.sport.summary import federations_context, federations_summary
from app.modules.sport.trash import KINDS as TRASH_KINDS

api_router = APIRouter()
api_router.include_router(api)

module = ModuleSpec(
    name="sport",
    label_key="module.sport",
    package_dir=Path(__file__).parent,
    resources=[
        Resource(MEMBERSHIP, "perm.athlete.federation", "sport", exportable=True),
        Resource(REFERENCE, "perm.sport.reference", "sport", admin_only=True),
    ],
    admin_tabs=[
        AdminTab(
            "federations",
            "sport.federations.title",
            "/admin/federations",
            "shield",
            55,
            lead_key="sport.federations.hint",
            affects=("admins", "coaches"),
            rare=True,
        ),
        AdminTab(
            "ranks",
            "sport.ranks.title",
            "/admin/ranks",
            "star",
            56,
            lead_key="sport.ranks.hint",
            affects=("all",),
            affects_note_key="sport.ranks.affects_note",
            rare=True,
        ),
        AdminTab(
            "weight_categories",
            "sport.weights.title",
            "/admin/weight-categories",
            "scale",
            57,
            lead_key="sport.weights.hint",
            affects=("admins", "coaches"),
            rare=True,
        ),
    ],
    api_router=api_router,
    web_router=web,
    models="app.modules.sport.models",
    seed=seed,
    extensions={
        AUDIT_ENTITY_EXTENSION_POINT: AUDIT_ENTITIES,
        TRASH_EXTENSION_POINT: TRASH_KINDS,
        KEEP_EXTENSION_POINT: RETENTION_KEEP,
        "athlete.sheet_section": [SHEET],
        "change.handler": [
            SavedRecordChangeHandler(
                membership_service,
                "federation_membership",
                "sport.entity.membership",
                "sport.field",
                "federations",
                {
                    "federation_id": federation_label,
                    "discipline_id": discipline_label,
                    "weight_category_id": category_label,
                },
            )
        ],
        "report.extension": [EXTENSION],
        "report.kind": REPORT_KINDS,
        "athlete.profile_section": [
            ProfileSection(
                key="federations",
                tab="sport",
                label_key="sport.section",
                template="sport/_section.html",
                context=federations_context,
                resource=MEMBERSHIP,
                icon="shield",
                order=10,
                default_open=False,
                summary=federations_summary,
            )
        ],
    },
    audiences=("coach",),
    area="competitions",
)
