"""Trials module: trial sessions, the newcomers they bring and their conversion into
memberships, with a public form "sign up for a trial" that opens without signing in.

Memberships are read through the registry only (``trials.memberships``): a club may switch
them off. The public routes are not part of ``web_router`` / ``api_router`` (those get the
module guard, which needs a signed-in user): they are contributed to the extension point
``core.public_router`` and check the module of the link's club themselves.
"""

from pathlib import Path

from app.core.attention import ATTENTION_EXTENSION_POINT
from app.core.audit.labels import AUDIT_ENTITY_EXTENSION_POINT
from app.core.jobs import JOB_EXTENSION_POINT, ScheduledJob, session_job
from app.core.models import STAFF_ROLES
from app.core.modules.registry import ModuleSpec, NavItem
from app.core.options import CLUB_OPTION_EXTENSION_POINT
from app.core.rbac.permissions import Resource
from app.core.retention import KEEP_EXTENSION_POINT, RETENTION_EXTENSION_POINT
from app.core.trash import TRASH_EXTENSION_POINT
from app.modules.athletes.extensions import (
    FLAGS,
    HEADER_BADGES,
    TRAINING_ACTION,
    FlagProvider,
    HeaderBadgeProvider,
    TrainingAction,
)
from app.modules.trials.attention import SOURCES as ATTENTION_SOURCES
from app.modules.trials.audit import ENTITIES as AUDIT_ENTITIES
from app.modules.trials.options import OPTIONS
from app.modules.trials.public_router import PUBLIC_ROUTER_EXTENSION_POINT
from app.modules.trials.public_router import router as public_router
from app.modules.trials.retention import KEEP
from app.modules.trials.retention import KINDS as RETENTION_KINDS
from app.modules.trials.router import api, web
from app.modules.trials.seed import seed
from app.modules.trials.service import (
    TRIAL,
    TrialRequested,
    TrialStatusChanged,
    header_badges,
    hourly_sync,
    list_flags,
    nav_count,
    training_href,
)
from app.modules.trials.trash import KINDS as TRASH_KINDS

__all__ = ["TrialRequested", "TrialStatusChanged", "module"]

module = ModuleSpec(
    name="trials",
    label_key="module.trials",
    package_dir=Path(__file__).parent,
    resources=[Resource(TRIAL, "perm.trial", "trials", supports_propose=False)],
    nav=[
        NavItem(
            "nav.trials",
            "/trials",
            "user-plus",
            permission=f"{TRIAL}.read",
            # Right under the schedule (28) in the group "athletes".
            order=28,
            group="athletes",
            roles=STAFF_ROLES,
            count=nav_count,
        )
    ],
    api_router=api,
    web_router=web,
    models="app.modules.trials.models",
    depends_on=["athletes", "groups"],
    seed=seed,
    extensions={
        ATTENTION_EXTENSION_POINT: ATTENTION_SOURCES,
        AUDIT_ENTITY_EXTENSION_POINT: AUDIT_ENTITIES,
        TRASH_EXTENSION_POINT: TRASH_KINDS,
        RETENTION_EXTENSION_POINT: RETENTION_KINDS,
        KEEP_EXTENSION_POINT: KEEP,
        CLUB_OPTION_EXTENSION_POINT: OPTIONS,
        HEADER_BADGES: [HeaderBadgeProvider(TRIAL, header_badges)],
        FLAGS: [FlagProvider(TRIAL, list_flags)],
        TRAINING_ACTION: [
            TrainingAction(
                "trial", "trials.action", "user-plus", f"{TRIAL}.create", training_href, order=20
            )
        ],
        JOB_EXTENSION_POINT: [
            ScheduledJob(
                "trials.conversions",
                session_job(hourly_sync),
                {"minute": 25},
                "Mark trials converted when the athlete has bought a membership",
                min_interval_seconds=600,
            )
        ],
        PUBLIC_ROUTER_EXTENSION_POINT: [public_router],
    },
    audiences=("coach",),
)
