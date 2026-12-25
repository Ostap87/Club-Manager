"""Family: athletes of the club who are father and child, brother and sister. They pair by
a QR code, the staff confirms; a confirmed parent gets the cabinet of a child under 18."""

from pathlib import Path

from app.core.attention import ATTENTION_EXTENSION_POINT
from app.core.audit.labels import AUDIT_ENTITY_EXTENSION_POINT
from app.core.modules.registry import ModuleSpec, NavItem
from app.core.options import CLUB_OPTION_EXTENSION_POINT
from app.modules.athletes.extensions import (
    FAMILY_LINKS,
    PORTAL_CARD,
    PORTAL_PROFILE,
    PROFILE_SECTION,
    FamilyLinkSource,
    PortalCard,
    ProfileSection,
)
from app.modules.athletes.service import CORE
from app.modules.family.attention import SOURCES as ATTENTION_SOURCES
from app.modules.family.audit import ENTITIES as AUDIT_ENTITIES
from app.modules.family.links import links
from app.modules.family.options import OPTIONS
from app.modules.family.router import (
    HOME,
    api,
    install_log_mask,
    portal_card,
    profile_context,
    web,
)
from app.modules.family.service import MODULE, link_changed, on_startup
from app.modules.portal.service import LINK_CHANGED


def _on_startup() -> None:
    install_log_mask()
    on_startup()


module = ModuleSpec(
    name=MODULE,
    label_key="module.family",
    package_dir=Path(__file__).parent,
    nav=[
        NavItem(
            "nav.my.family",
            HOME,
            "users",
            order=14,
            group="mine",
            hideable=False,
            section=False,
            roles=("athlete",),
        )
    ],
    api_router=api,
    web_router=web,
    models="app.modules.family.models",
    depends_on=["athletes", "portal", "attendance"],
    requires=("portal",),
    on_startup=_on_startup,
    extensions={
        AUDIT_ENTITY_EXTENSION_POINT: AUDIT_ENTITIES,
        ATTENTION_EXTENSION_POINT: ATTENTION_SOURCES,
        CLUB_OPTION_EXTENSION_POINT: OPTIONS,
        FAMILY_LINKS: [FamilyLinkSource(links)],
        LINK_CHANGED: [link_changed],
        PROFILE_SECTION: [
            ProfileSection(
                key="family",
                tab="contact",
                label_key="family.section.title",
                template="family/_profile.html",
                context=profile_context,
                resource=CORE,
                icon="users",
                order=25,
                collapsible=False,
            )
        ],
        PORTAL_CARD: [
            PortalCard(
                key="family",
                label_key="family.section.title",
                template="family/_portal.html",
                context=portal_card,
                icon="users",
                order=10,
                section=PORTAL_PROFILE,
            )
        ],
    },
    audiences=("coach", "athlete"),
    area="athletes",
)
