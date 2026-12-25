"""Contacts module (internal name ``helpers``): each user's private list of people who
help the coach or the club (competition organisation, transport, purchases, media...) and
of outside contacts such as the IT administrator or the security of a venue.
Only the owner sees their list; they may share it with chosen users of the club at the
read or write level. A helper may be linked to an athlete, who then gets a
badge visible only to users who can see that entry."""

from pathlib import Path

from app.core.audit.labels import AUDIT_ENTITY_EXTENSION_POINT
from app.core.modules.registry import ModuleSpec, NavItem
from app.core.rbac.permissions import Resource
from app.core.web.release import APIRouter
from app.modules.athletes.extensions import HeaderBadgeProvider
from app.modules.helpers.audit import ENTITIES as AUDIT_ENTITIES
from app.modules.helpers.router import api, header_badges, web
from app.modules.helpers.seed import seed
from app.modules.helpers.service import HELPER

api_router = APIRouter()
api_router.include_router(api)

module = ModuleSpec(
    name="helpers",
    label_key="module.helpers",
    package_dir=Path(__file__).parent,
    resources=[
        Resource(
            HELPER,
            "perm.helper",
            "helpers",
            # Only "none" and "read": who may change a shared list is decided by its
            # owner when sharing it, never by this level.
            read_only=True,
            level_labels=(("read", "helpers.level.read"),),
        )
    ],
    nav=[
        NavItem("nav.helpers", "/helpers", "user-plus", f"{HELPER}.read", order=85, group="comms")
    ],
    api_router=api_router,
    web_router=web,
    models="app.modules.helpers.models",
    depends_on=["athletes"],
    seed=seed,
    extensions={
        AUDIT_ENTITY_EXTENSION_POINT: AUDIT_ENTITIES,
        "athlete.header_badges": [HeaderBadgeProvider(HELPER, header_badges)],
    },
    audiences=("coach",),
)
