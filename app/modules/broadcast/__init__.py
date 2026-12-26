"""Broadcasts: one window to write to a group, chosen athletes, debtors or everybody, now
or on a schedule, over the channels a person has; and the history of what was sent.

The messages go through the notifications' queue; this module has none of its own."""

from pathlib import Path

from app.core.audit.labels import AUDIT_ENTITY_EXTENSION_POINT
from app.core.jobs import JOB_EXTENSION_POINT
from app.core.models import STAFF_ROLES
from app.core.modules.registry import ModuleSpec, NavItem
from app.core.rbac.permissions import Resource
from app.modules.athletes.extensions import (
    SELECTION_LINKS,
    TRAINING_ACTION,
    SelectionLink,
    TrainingAction,
)
from app.modules.broadcast import engine
from app.modules.broadcast.audit import ENTITIES as AUDIT_ENTITIES
from app.modules.broadcast.jobs import JOBS
from app.modules.broadcast.router import api, web
from app.modules.broadcast.seed import seed
from app.modules.broadcast.sources import training_href
from app.modules.notifications.guard import DELIVERY_GUARD, DeliveryGuard

module = ModuleSpec(
    name=engine.MODULE,
    label_key="module.broadcast",
    package_dir=Path(__file__).parent,
    # notifications: the queue; portal: who has the cabinet of an athlete.
    depends_on=["athletes", "notifications", "portal"],
    requires=("notifications",),
    resources=[
        Resource(
            engine.RESOURCE,
            "perm.broadcast",
            engine.MODULE,
            supports_propose=False,
            exportable=True,  # the results of a poll as a file
        )
    ],
    nav=[
        NavItem(
            "nav.broadcasts",
            "/broadcasts",
            "megaphone",
            permission=f"{engine.RESOURCE}.read",
            order=72,
            group="comms",
            bar_label_key="nav.broadcasts.short",
            roles=STAFF_ROLES,
        )
    ],
    api_router=api,
    web_router=web,
    models="app.modules.broadcast.models",
    seed=seed,
    extensions={
        AUDIT_ENTITY_EXTENSION_POINT: AUDIT_ENTITIES,
        JOB_EXTENSION_POINT: JOBS,
        SELECTION_LINKS: [
            SelectionLink(
                "message",
                "broadcast.selected",
                "/broadcasts/selected",
                engine.CREATE,
                icon="megaphone",
                order=80,
                one="/broadcasts/start",
            )
        ],
        TRAINING_ACTION: [
            TrainingAction(
                "broadcast",
                "broadcast.action.group",
                "megaphone",
                f"{engine.RESOURCE}.create",
                training_href,
                order=30,
            )
        ],
        DELIVERY_GUARD: [DeliveryGuard(engine.KINDS, engine.check)],
    },
    audiences=("coach",),
)
