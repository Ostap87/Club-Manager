"""Profiles module: every user's own profile ("Мій профіль") and coach cards with the
history of coach assignments."""

from pathlib import Path

from app.core.models import STAFF_ROLES
from app.core.modules.registry import (
    HOME_HEADER_EXTENSION_POINT,
    AdminTab,
    HomeHeader,
    ModuleSpec,
    NavItem,
)
from app.core.rbac.permissions import Resource
from app.core.search import SEARCH_EXTENSION_POINT
from app.core.trash import TRASH_EXTENSION_POINT
from app.core.usermenu import USER_AVATAR_EXTENSION_POINT
from app.modules.athletes.extensions import PROFILE_SECTION, ProfileSection
from app.modules.profiles.avatar import AVATAR
from app.modules.profiles.extensions import PROFILE_TAB, ProfileTab
from app.modules.profiles.router import api, home_header, web
from app.modules.profiles.search import SEARCH
from app.modules.profiles.seed import seed
from app.modules.profiles.service import COACH, PROFILE
from app.modules.profiles.trash import KINDS as TRASH_KINDS
from app.modules.profiles.widgets import athlete_coaches

module = ModuleSpec(
    name="profiles",
    label_key="module.profiles",
    package_dir=Path(__file__).parent,
    depends_on=["athletes"],
    resources=[
        # Own profile is always editable by its user; this level lets a coach read the
        # contact details of other users (on coach pages).
        Resource(PROFILE, "perm.profile", "profiles", supports_propose=False),
        Resource(COACH, "perm.coach", "profiles", supports_propose=False),
    ],
    nav=[
        NavItem(
            "nav.coaches",
            "/coaches",
            "id-badge",
            permission=f"{COACH}.read",
            order=70,
            paths=("/api/v1/coach-assignments",),
            group="club",
        ),
        # place="user": its home is the user menu of the top bar (it stays in the sidebar
        # until that menu exists, see build_nav).
        NavItem(
            "nav.me",
            "/me",
            "user",
            order=90,
            hideable=False,
            group="club",
            roles=STAFF_ROLES,
            place="user",
        ),
    ],
    admin_tabs=[
        AdminTab("coaches", "profiles.admin.tab", "/admin/coaches", "id-badge", 60, "people")
    ],
    api_router=api,
    web_router=web,
    models="app.modules.profiles.models",
    seed=seed,
    extensions={
        TRASH_EXTENSION_POINT: TRASH_KINDS,
        PROFILE_TAB: [ProfileTab("profile", "profiles.me.tab", "/me", "user", 10)],
        HOME_HEADER_EXTENSION_POINT: [HomeHeader("profiles/_home_header.html", home_header)],
        SEARCH_EXTENSION_POINT: SEARCH,
        USER_AVATAR_EXTENSION_POINT: [AVATAR],
        PROFILE_SECTION: [
            ProfileSection(
                key="coaches",
                label_key="profiles.athlete_section",
                template="profiles/_athlete_section.html",
                context=athlete_coaches,
                resource=COACH,
                icon="id-badge",
                order=15,
            )
        ],
    },
)
