"""Profiles module: every user's own profile ("Мій профіль") and coach cards with the
history of coach assignments."""

from pathlib import Path

from app.core.attention import ATTENTION_EXTENSION_POINT
from app.core.audit.labels import AUDIT_ENTITY_EXTENSION_POINT
from app.core.invitations.service import FIRST_STEP
from app.core.models import STAFF_ROLES
from app.core.modules.registry import AdminTab, ModuleSpec, NavItem
from app.core.rbac.permissions import Resource
from app.core.search import SEARCH_EXTENSION_POINT
from app.core.trash import TRASH_EXTENSION_POINT
from app.core.usermenu import USER_AVATAR_EXTENSION_POINT
from app.modules.athletes.extensions import COACH_CONTACTS, PROFILE_SECTION, ProfileSection
from app.modules.profiles.audit import ENTITIES as AUDIT_ENTITIES
from app.modules.profiles.avatar import AVATAR
from app.modules.profiles.extensions import PROFILE_TAB, ProfileTab
from app.modules.profiles.families import ATTENTION as ATTENTION_SOURCES
from app.modules.profiles.families import contacts as coach_contacts
from app.modules.profiles.families import first_step
from app.modules.profiles.router import api, web
from app.modules.profiles.search import SEARCH
from app.modules.profiles.seed import seed
from app.modules.profiles.service import COACH, PROFILE
from app.modules.profiles.summary import summary as block_summary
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
        # Both are pages to look at: the managing is the administrator's.
        Resource(PROFILE, "perm.profile", "profiles", read_only=True),
        Resource(COACH, "perm.coach", "profiles", read_only=True),
    ],
    nav=[
        NavItem(
            "nav.coaches",
            "/coaches",
            "id-badge",
            permission=f"{COACH}.read",
            order=70,
            paths=("/api/v1/coach-assignments", "/api/v1/coach-contacts"),
            group="club",
        ),
        # place="user": it is shown in the user menu of the top bar, not in the sidebar
        # (build_nav skips it; app/core/usermenu.py lists it).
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
        AdminTab(
            "coaches",
            "profiles.admin.tab",
            "/admin/coaches",
            "id-badge",
            25,
            "people",
            lead_key="profiles.admin.hint",
            affects=("all",),
            affects_note_key="profiles.admin.affects_note",
        )
    ],
    api_router=api,
    web_router=web,
    models="app.modules.profiles.models",
    seed=seed,
    extensions={
        ATTENTION_EXTENSION_POINT: ATTENTION_SOURCES,
        AUDIT_ENTITY_EXTENSION_POINT: AUDIT_ENTITIES,
        COACH_CONTACTS: [coach_contacts],
        FIRST_STEP: [first_step],
        TRASH_EXTENSION_POINT: TRASH_KINDS,
        PROFILE_TAB: [ProfileTab("profile", "profiles.me.tab", "/me", "user", 10)],
        SEARCH_EXTENSION_POINT: SEARCH,
        USER_AVATAR_EXTENSION_POINT: [AVATAR],
        PROFILE_SECTION: [
            ProfileSection(
                key="coaches",
                tab="overview",
                label_key="profiles.athlete_section",
                template="profiles/_athlete_section.html",
                context=athlete_coaches,
                resource=COACH,
                icon="id-badge",
                order=40,
                summary=block_summary,
            )
        ],
    },
    audiences=("coach",),
)
