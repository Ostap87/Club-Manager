"""My team ("Моя команда", owner's decision Q2-6): a head coach appoints his coaches and
assistants, a coach his assistants: invites them with the usual invitation link, narrows
their rights (never wider than his own) and takes them out of the club (softly).

The right to do it is the resource ``staff.appoint``; the administrator switches it off
for a person or a role in the rights matrix."""

from pathlib import Path

from app.core.audit.labels import AUDIT_ENTITY_EXTENSION_POINT
from app.core.modules.registry import ModuleSpec, NavItem
from app.core.rbac.appoint import APPOINT
from app.core.rbac.permissions import Resource
from app.modules.myteam.audit import ENTITIES as AUDIT_ENTITIES
from app.modules.myteam.router import api, web
from app.modules.myteam.service import MODULE, PATH

module = ModuleSpec(
    name=MODULE,
    label_key="module.myteam",
    package_dir=Path(__file__).parent,
    resources=[
        # read: see one's own appointees; write: invite, narrow and remove them.
        Resource(APPOINT, "perm.staff.appoint", MODULE, supports_propose=False),
    ],
    nav=[
        NavItem(
            "nav.myteam",
            PATH,
            "users",
            permission=f"{APPOINT}.read",
            order=75,
            group="club",
            roles=("coach",),
        ),
    ],
    api_router=api,
    web_router=web,
    audiences=("coach",),
    extensions={AUDIT_ENTITY_EXTENSION_POINT: AUDIT_ENTITIES},
)
