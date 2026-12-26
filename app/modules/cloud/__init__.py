"""Cloud module: extra copies of stored files and backups in Google Drive.

The local copy stays the source of truth; the cloud keeps an additional copy (encrypted for
sensitive areas). Web requests only queue work; the ``cloud.sync`` / ``cloud.verify`` jobs
and the connect thread talk to the cloud. See ``docs/cloud.md``.
"""

from __future__ import annotations

from pathlib import Path

from app.core.attention import ATTENTION_EXTENSION_POINT
from app.core.audit.labels import AUDIT_ENTITY_EXTENSION_POINT
from app.core.backup.service import BACKUP_CREATED_EXTENSION_POINT
from app.core.jobs import JOB_EXTENSION_POINT
from app.core.modules.registry import AdminTab, DashboardWidget, ModuleSpec
from app.core.rbac.permissions import Resource
from app.core.storage import STORAGE_LISTENER_EXTENSION_POINT
from app.core.storage.space import QUOTA_EXTENSION_POINT
from app.modules.cloud.attention import SOURCES as ATTENTION_SOURCES
from app.modules.cloud.attention import page_waits
from app.modules.cloud.audit import ENTITIES as AUDIT_ENTITIES
from app.modules.cloud.jobs import JOBS
from app.modules.cloud.router import api, install_template_globals, web, widget_context
from app.modules.cloud.service import RESOURCE, quota_info
from app.modules.cloud.sync import on_backup_created, on_storage_event

module = ModuleSpec(
    name="cloud",
    label_key="module.cloud",
    package_dir=Path(__file__).parent,
    resources=[
        Resource(
            RESOURCE,
            "perm.cloud",
            "cloud",
            supports_propose=False,
            level_labels=(
                ("read", "cloud.level.read"),
                ("write", "cloud.level.write"),
            ),
        )
    ],
    widgets=[
        DashboardWidget(
            key="cloud_sync",
            template="cloud/_widget.html",
            context=widget_context,
            pick_label_key="cloud.widget.title",
            admin_right="admin.options",
            order=46,
        )
    ],
    admin_tabs=[
        AdminTab(
            "cloud",
            "cloud.tab",
            "/admin/cloud",
            "cloud",
            82,
            "data",
            lead_key="cloud.admin.lead",
            affects=("admins", "coaches"),
            affects_note_key="cloud.admin.affects_note",
            rare=True,
            waiting=page_waits,
        )
    ],
    api_router=api,
    web_router=web,
    models="app.modules.cloud.models",
    on_startup=install_template_globals,
    extensions={
        ATTENTION_EXTENSION_POINT: ATTENTION_SOURCES,
        AUDIT_ENTITY_EXTENSION_POINT: AUDIT_ENTITIES,
        JOB_EXTENSION_POINT: JOBS,
        STORAGE_LISTENER_EXTENSION_POINT: [on_storage_event],
        BACKUP_CREATED_EXTENSION_POINT: [on_backup_created],
        QUOTA_EXTENSION_POINT: [quota_info],
    },
    audiences=("coach",),
    area="data",
)
