"""Storage monitor: free disk space of ``data/``, size breakdown, cloud quota, warnings.

Works without any cloud. The upload guard itself lives in core (``app.core.storage``) so
it applies even when this module is switched off; this module adds the admin tab, the
admin banner, the dashboard widget and the daily "storage low" notification.
"""

from __future__ import annotations

from pathlib import Path

from app.core.attention import ATTENTION_EXTENSION_POINT
from app.core.audit.labels import AUDIT_ENTITY_EXTENSION_POINT
from app.core.jobs import JOB_EXTENSION_POINT
from app.core.modules.registry import AdminTab, DashboardWidget, ModuleSpec
from app.modules.storage_monitor.attention import SOURCES as ATTENTION_SOURCES
from app.modules.storage_monitor.audit import ENTITIES as AUDIT_ENTITIES
from app.modules.storage_monitor.jobs import JOBS
from app.modules.storage_monitor.router import (
    api,
    install_template_globals,
    web,
    widget_context,
)

module = ModuleSpec(
    name="storage_monitor",
    label_key="module.storage_monitor",
    package_dir=Path(__file__).parent,
    admin_tabs=[
        AdminTab(
            "storage",
            "storage_monitor.tab",
            "/admin/storage",
            "server",
            84,
            "data",
            lead_key="storage_monitor.admin.lead",
            affects=("admins",),
            affects_note_key="storage_monitor.admin.affects_note",
            head_only=True,
        )
    ],
    widgets=[
        DashboardWidget(
            key="storage_space",
            template="storage_monitor/_widget.html",
            context=widget_context,
            admin_only=True,
            order=95,
        )
    ],
    api_router=api,
    web_router=web,
    on_startup=install_template_globals,
    extensions={
        ATTENTION_EXTENSION_POINT: ATTENTION_SOURCES,
        JOB_EXTENSION_POINT: JOBS,
        AUDIT_ENTITY_EXTENSION_POINT: AUDIT_ENTITIES,
    },
    audiences=(),
    area="service",
)
