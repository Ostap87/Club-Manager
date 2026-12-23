"""Expenses of the club («Витрати»): what was paid, when, for what and the scan of the
receipt, with the club's own categories, a month's total, a CSV export and a card
«Доходи й витрати» on the monthly summary. Administrators only until one of them grants
the right to a coach."""

from pathlib import Path

from app.core.audit.labels import AUDIT_ENTITY_EXTENSION_POINT
from app.core.models import STAFF_ROLES
from app.core.modules.registry import ModuleSpec, NavItem
from app.core.rbac.permissions import Resource
from app.core.trash import TRASH_EXTENSION_POINT
from app.modules.expenses.audit import ENTITIES as AUDIT_ENTITIES
from app.modules.expenses.router import api, web
from app.modules.expenses.seed import seed
from app.modules.expenses.service import EXPENSE, MODULE
from app.modules.expenses.summary import SECTIONS, SUMMARY_SECTION
from app.modules.expenses.trash import KINDS as TRASH_KINDS

module = ModuleSpec(
    name=MODULE,
    label_key="module.expenses",
    package_dir=Path(__file__).parent,
    resources=[
        # The presets of the staff roles never include it (``app/core/rbac/presets.py``):
        # an administrator grants it on purpose. The CSV needs the write level.
        Resource(EXPENSE, "perm.expense", MODULE, supports_propose=False, exportable=True)
    ],
    nav=[
        NavItem(
            "nav.expenses",
            "/expenses",
            "wallet",
            permission=f"{EXPENSE}.read",
            order=62,
            group="club",
            roles=STAFF_ROLES,
        )
    ],
    api_router=api,
    web_router=web,
    models="app.modules.expenses.models",
    seed=seed,
    extensions={
        AUDIT_ENTITY_EXTENSION_POINT: AUDIT_ENTITIES,
        TRASH_EXTENSION_POINT: TRASH_KINDS,
        SUMMARY_SECTION: SECTIONS,
    },
    audiences=("coach",),
)
