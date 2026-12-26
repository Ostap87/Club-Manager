"""Groups module: training groups ("Kids 7-10") with their members and a weekly
schedule. The schedule opens the attendance sheet with the group's own list, so the
coach marks the people of this training, not the whole club. A plan of the week says
what each group works on. A group may have a limit of places and a waiting list. One
training may be cancelled, moved or led by a substitute without touching the weekly
schedule."""

from pathlib import Path

from app.core.attention import ATTENTION_EXTENSION_POINT
from app.core.audit.labels import AUDIT_ENTITY_EXTENSION_POINT
from app.core.modules.registry import HomeFact, ModuleSpec, NavItem
from app.core.rbac.permissions import Resource
from app.core.search import SEARCH_EXTENSION_POINT
from app.core.web.release import APIRouter
from app.modules.athletes.extensions import (
    BULK_ACTIONS,
    FAMILY_COACHES,
    PORTAL_CARD,
    PORTAL_TRAININGS,
    PROFILE_SECTION,
    TIMELINE,
    ProfileSection,
    TimelineProvider,
)
from app.modules.attendance.extensions import ROSTER_SOURCE, RosterSource
from app.modules.groups.attention import SOURCES as ATTENTION_SOURCES
from app.modules.groups.audit import ENTITIES as AUDIT_ENTITIES
from app.modules.groups.bulk import GroupAction
from app.modules.groups.change_routes import api as change_api
from app.modules.groups.change_routes import web as change_web
from app.modules.groups.history import entries as history
from app.modules.groups.plan_routes import api as plan_api
from app.modules.groups.plan_routes import web as plan_web
from app.modules.groups.plans import PLAN
from app.modules.groups.portal import CARD as PORTAL
from app.modules.groups.portal import coming, family_coaches
from app.modules.groups.reports import EXTENSION
from app.modules.groups.router import api, home_today, profile_context, web
from app.modules.groups.search import SEARCH
from app.modules.groups.seed import seed
from app.modules.groups.service import (
    GROUP,
    SOURCE_KEY,
    day_trainings,
    resolve_roster,
    source_names,
    training_closed,
    training_leader,
)
from app.modules.groups.spells import sizes, spells
from app.modules.groups.summary import summary as block_summary
from app.modules.groups.tours import TOURS
from app.modules.groups.waitlist import on_startup

api_router = APIRouter()
api_router.include_router(api)
api_router.include_router(plan_api)
api_router.include_router(change_api)
web_router = APIRouter()
web_router.include_router(plan_web)
web_router.include_router(change_web)
web_router.include_router(web)

module = ModuleSpec(
    tours=list(TOURS),
    name="groups",
    label_key="module.groups",
    package_dir=Path(__file__).parent,
    resources=[
        # "propose": the group of athletes changes after an approval (the bulk action);
        # the pages of the groups themselves need "write".
        Resource(GROUP, "perm.training.group", "groups"),
        Resource(PLAN, "perm.training.plan", "groups", supports_propose=False),
    ],
    nav=[
        NavItem(
            "nav.schedule",
            "/schedule",
            "clock",
            permission=f"{GROUP}.read",
            order=28,
            group="training",
            # The first thing a coach opens: what is on today and who comes.
            role_order=(("coach", 4),),
        )
    ],
    home_facts=[
        HomeFact(
            "schedule_today",
            "groups.home.today",
            href="/schedule",
            items=home_today,
            permission=f"{GROUP}.read",
            icon="clock",
            order=5,
        )
    ],
    api_router=api_router,
    web_router=web_router,
    models="app.modules.groups.models",
    depends_on=["athletes", "attendance"],
    seed=seed,
    # An athlete who leaves the club gives up the places and the queues.
    on_startup=on_startup,
    extensions={
        TIMELINE: [
            TimelineProvider(GROUP, history, "group"),
        ],
        ATTENTION_EXTENSION_POINT: ATTENTION_SOURCES,
        AUDIT_ENTITY_EXTENSION_POINT: AUDIT_ENTITIES,
        BULK_ACTIONS: [GroupAction()],
        PORTAL_CARD: [PORTAL],
        PORTAL_TRAININGS: [coming],
        FAMILY_COACHES: [family_coaches],
        ROSTER_SOURCE: [
            RosterSource(
                SOURCE_KEY,
                resolve_roster,
                trainings=day_trainings,
                resource=GROUP,
                closed=training_closed,
                leader=training_leader,
                names=source_names,
                spells=spells,
                sizes=sizes,
            )
        ],
        SEARCH_EXTENSION_POINT: SEARCH,
        "report.extension": [EXTENSION],
        PROFILE_SECTION: [
            ProfileSection(
                key="groups",
                tab="training",
                label_key="groups.profile.title",
                template="groups/_profile.html",
                context=profile_context,
                resource=GROUP,
                icon="users",
                order=30,
                summary=block_summary,
            )
        ],
    },
    audiences=("coach", "athlete"),
)
