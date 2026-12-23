"""Portal module: the personal cabinet of an athlete. An account of the athlete (from 15)
or of a parent (until the athlete is 18) is created by an invitation and sees only the
data of the athletes linked to it. Other modules add their cards to the cabinet through
``athlete.portal_card``."""

from pathlib import Path

from app.core.audit.labels import AUDIT_ENTITY_EXTENSION_POINT
from app.core.invitations.service import INVITE_OPTION as INVITE_OPTION_POINT
from app.core.modules.registry import (
    ACTOR_ROLE_LABEL_EXTENSION_POINT,
    HOME_PAGE_EXTENSION_POINT,
    TOPBAR_PANEL_EXTENSION_POINT,
    HomePage,
    ModuleSpec,
    NavItem,
    TopbarPanel,
)
from app.core.rbac.permissions import Resource
from app.modules.athletes.extensions import (
    FAMILY_LINKS,
    PROFILE_SECTION,
    FamilyLinkSource,
    ProfileSection,
)
from app.modules.portal import entry_code
from app.modules.portal.audit import ENTITIES as AUDIT_ENTITIES
from app.modules.portal.family import links as family_links
from app.modules.portal.router import api, profile_context, web
from app.modules.portal.service import ACCOUNT, INVITE_OPTION, role_label

ATHLETE_ROLES = ("athlete",)

module = ModuleSpec(
    name="portal",
    label_key="module.portal",
    package_dir=Path(__file__).parent,
    resources=[Resource(ACCOUNT, "perm.athlete.account", "portal", supports_propose=False)],
    nav=[NavItem("nav.portal", "/my", "user", order=0, hideable=False, roles=ATHLETE_ROLES)],
    api_router=api,
    web_router=web,
    models="app.modules.portal.models",
    depends_on=["athletes"],
    athlete_paths=("/my", "/api/v1/my"),
    extensions={
        AUDIT_ENTITY_EXTENSION_POINT: AUDIT_ENTITIES,
        HOME_PAGE_EXTENSION_POINT: [HomePage(roles=ATHLETE_ROLES, href="/my")],
        INVITE_OPTION_POINT: [INVITE_OPTION],
        TOPBAR_PANEL_EXTENSION_POINT: [
            TopbarPanel(
                "entry_code", "portal/_entry_code.html", entry_code.panel, roles=ATHLETE_ROLES
            )
        ],
        ACTOR_ROLE_LABEL_EXTENSION_POINT: [role_label],
        # Children of one cabinet account are one family (membership discounts ask).
        FAMILY_LINKS: [FamilyLinkSource(family_links)],
        PROFILE_SECTION: [
            ProfileSection(
                key="portal",
                tab="contact",
                label_key="portal.section.title",
                template="portal/_profile.html",
                context=profile_context,
                resource=ACCOUNT,
                icon="key",
                order=30,
                collapsible=False,
            )
        ],
    },
    audiences=("coach", "athlete"),
    area="club",
)
