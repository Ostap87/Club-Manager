"""Polls module: a question sent with a broadcast, answered in Telegram or in the personal
cabinet, one answer per athlete. The rights are those of the broadcasts."""

from pathlib import Path

from app.core.audit.labels import AUDIT_ENTITY_EXTENSION_POINT
from app.core.jobs import JOB_EXTENSION_POINT
from app.core.modules.registry import ModuleSpec, NavItem
from app.modules.athletes.extensions import PORTAL_CARD, PortalCard
from app.modules.broadcast.message_types import MESSAGE_TYPE
from app.modules.notifications.telegram import TELEGRAM_UPDATE_HANDLER
from app.modules.polls.audit import ENTITIES as AUDIT_ENTITIES
from app.modules.polls.jobs import JOBS
from app.modules.polls.message import MESSAGE_TYPES
from app.modules.polls.router import api, cabinet_count, portal_card, web
from app.modules.polls.seed import seed
from app.modules.polls.telegram import HANDLER

module = ModuleSpec(
    name="polls",
    label_key="module.polls",
    package_dir=Path(__file__).parent,
    nav=[
        NavItem(
            "nav.my_polls",
            "/my/polls",
            "clipboard",
            order=5,
            hideable=False,
            section=False,
            roles=("athlete",),
            count=cabinet_count,
        ),
    ],
    api_router=api,
    web_router=web,
    models="app.modules.polls.models",
    depends_on=["athletes", "portal", "notifications", "broadcast"],
    requires=("broadcast",),
    seed=seed,
    extensions={
        AUDIT_ENTITY_EXTENSION_POINT: AUDIT_ENTITIES,
        JOB_EXTENSION_POINT: JOBS,
        MESSAGE_TYPE: MESSAGE_TYPES,
        TELEGRAM_UPDATE_HANDLER: [HANDLER],
        PORTAL_CARD: [
            PortalCard(
                key="polls",
                label_key="polls.portal.title",
                template="polls/_portal.html",
                context=portal_card,
                icon="clipboard",
                order=0,
            )
        ],
    },
    audiences=("coach", "athlete"),
    area="comms",
)
