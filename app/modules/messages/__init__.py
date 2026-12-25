"""Messages module: threads between the club and the personal cabinets, and
announcements for a group, a member club or everybody. No attachments, no e-mail: what
is written here is read in the application."""

from pathlib import Path

from app.core.attention import ATTENTION_EXTENSION_POINT
from app.core.audit.labels import AUDIT_ENTITY_EXTENSION_POINT
from app.core.models import STAFF_ROLES
from app.core.modules.registry import HomeAction, ModuleSpec, NavItem
from app.core.rbac.permissions import Resource
from app.modules.athletes.extensions import (
    PORTAL_CARD,
    PROFILE_SECTION,
    PROGRAM_CHAT,
    PortalCard,
    ProfileSection,
)
from app.modules.messages.attention import SOURCES as ATTENTION_SOURCES
from app.modules.messages.audit import ENTITIES as AUDIT_ENTITIES
from app.modules.messages.chat import CHAT
from app.modules.messages.router import (
    api,
    cabinet_count,
    portal_brief,
    profile_context,
    staff_unread,
    web,
)
from app.modules.messages.seed import seed
from app.modules.messages.service import MESSAGE

module = ModuleSpec(
    name="messages",
    label_key="module.messages",
    package_dir=Path(__file__).parent,
    resources=[Resource(MESSAGE, "perm.message", "messages", supports_propose=False)],
    nav=[
        NavItem(
            "nav.messages",
            "/messages",
            "message",
            permission=f"{MESSAGE}.read",
            order=71,
            group="comms",
            child_label_key="nav.messages.short",
            bar_label_key="nav.messages.short",
            roles=STAFF_ROLES,
            count=staff_unread,
        ),
        NavItem(
            "nav.my_messages",
            "/my/messages",
            "message",
            order=3,
            hideable=False,
            # The staff's entry is the module's section: hiding it from a coach hides
            # the messages from that coach, and leaves the cabinets alone.
            section=False,
            roles=("athlete",),
            count=cabinet_count,
        ),
    ],
    home_actions=[
        HomeAction(
            "messages.home.announce",
            "/messages/announcements",
            "megaphone",
            f"{MESSAGE}.update",
            order=40,
        )
    ],
    api_router=api,
    web_router=web,
    models="app.modules.messages.models",
    depends_on=["athletes", "portal"],
    seed=seed,
    extensions={
        ATTENTION_EXTENSION_POINT: ATTENTION_SOURCES,
        AUDIT_ENTITY_EXTENSION_POINT: AUDIT_ENTITIES,
        PROGRAM_CHAT: [CHAT],
        PORTAL_CARD: [
            PortalCard(
                key="messages",
                label_key="messages.portal.title",
                icon="megaphone",
                order=1,
                brief=portal_brief,
            )
        ],
        PROFILE_SECTION: [
            ProfileSection(
                key="messages",
                tab="contact",
                label_key="messages.section.title",
                template="messages/_profile.html",
                context=profile_context,
                resource=MESSAGE,
                icon="message",
                order=10,
                collapsible=False,
            )
        ],
    },
    audiences=("coach", "athlete"),
)
