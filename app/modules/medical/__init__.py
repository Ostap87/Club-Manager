"""Medical module: athletes' medical certificates with scans, statuses and reminders."""

from pathlib import Path

from app.core.modules.registry import DashboardWidget, ModuleSpec, NavItem
from app.core.rbac.permissions import Resource
from app.modules.athletes.extensions import PROFILE_SECTION, SHEET_SECTION, ProfileSection
from app.modules.medical import widgets
from app.modules.medical.events import MedicalCertExpiring
from app.modules.medical.handlers import MedicalChangeHandler
from app.modules.medical.jobs import daily_check
from app.modules.medical.reports import EXTENSION
from app.modules.medical.router import api, web
from app.modules.medical.seed import seed
from app.modules.medical.service import MEDICAL
from app.modules.medical.sheet import SHEET

__all__ = ["MedicalCertExpiring", "daily_check", "module"]

module = ModuleSpec(
    name="medical",
    label_key="module.medical",
    package_dir=Path(__file__).parent,
    depends_on=["athletes"],
    resources=[Resource(MEDICAL, "perm.medical", "medical")],
    nav=[NavItem("nav.medical", "/medical", "heart", permission=f"{MEDICAL}.read", order=60)],
    widgets=[
        DashboardWidget(
            key="medical_overview",
            template="medical/_widget.html",
            context=widgets.overview,
            permission=f"{MEDICAL}.read",
            order=60,
        )
    ],
    api_router=api,
    web_router=web,
    models="app.modules.medical.models",
    seed=seed,
    extensions={
        "change.handler": [MedicalChangeHandler()],
        "report.extension": [EXTENSION],
        SHEET_SECTION: [SHEET],
        PROFILE_SECTION: [
            ProfileSection(
                key="medical",
                label_key="medical.profile.title",
                template="medical/_profile.html",
                context=widgets.profile,
                resource=MEDICAL,
                icon="heart",
                order=60,
            )
        ],
    },
)
