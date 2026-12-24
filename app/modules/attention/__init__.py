"""Attention module: «Потребує уваги», one list of what waits for somebody to act.

It knows none of the modules it shows: they contribute ``AttentionSource`` objects under
``attention.source`` (``app/core/attention.py``). The module itself keeps only what a
person postponed or marked as solved, and which problems of the program its owner was
told about (:mod:`.troubles`)."""

from pathlib import Path

from app.core.attention import ATTENTION_EXTENSION_POINT
from app.core.audit.labels import AUDIT_ENTITY_EXTENSION_POINT
from app.core.jobs import JOB_EXTENSION_POINT, ScheduledJob, session_job
from app.core.models import STAFF_ROLES
from app.core.modules.registry import DashboardWidget, ModuleSpec, NavItem
from app.core.options import CLUB_OPTION_EXTENSION_POINT
from app.modules.attention.audit import ENTITIES as AUDIT_ENTITIES
from app.modules.attention.options import OPTIONS
from app.modules.attention.router import api, web, widget
from app.modules.attention.service import MODULE, has_sources, sweep
from app.modules.attention.sources import SOURCES
from app.modules.attention.troubles import tell

module = ModuleSpec(
    name=MODULE,
    label_key="module.attention",
    package_dir=Path(__file__).parent,
    nav=[
        # Right under «Головна»; no permission: what is on the page depends on the rights
        # of the sections it comes from.
        NavItem(
            "nav.attention",
            "/attention",
            "inbox",
            order=1,
            roles=STAFF_ROLES,
            bar=False,
            useful=has_sources,
        )
    ],
    widgets=[
        DashboardWidget(
            key="attention",
            label_key="attention.title",
            template="attention/_widget.html",
            context=widget,
            order=5,
            width=2,
        )
    ],
    api_router=api,
    web_router=web,
    models="app.modules.attention.models",
    extensions={
        ATTENTION_EXTENSION_POINT: SOURCES,
        CLUB_OPTION_EXTENSION_POINT: OPTIONS,
        AUDIT_ENTITY_EXTENSION_POINT: AUDIT_ENTITIES,
        JOB_EXTENSION_POINT: [
            ScheduledJob(
                "attention.sweep",
                session_job(sweep),
                {"minute": "*/15"},
                "Show again what was postponed or solved once its cause is gone or changed",
                min_interval_seconds=300,
            ),
            ScheduledJob(
                "attention.tell",
                session_job(tell),
                {"minute": "4-59/15"},
                "Tell the owner what of the program does not work, and that it works again",
                min_interval_seconds=300,
            ),
        ],
    },
    audiences=("coach",),
    area="service",
)
