"""Private trainings: a coach with one or several athletes outside the groups.

A held training is given to ``athlete.training_visits`` as a private visit; the membership
module charges it to a membership whose plan counts private trainings. For the coach's page
of a day: ``training.day`` (``service.day_trainings``).
"""

from pathlib import Path

from app.core.audit.labels import AUDIT_ENTITY_EXTENSION_POINT
from app.core.models import STAFF_ROLES
from app.core.modules.registry import HomeFact, ModuleSpec, NavItem
from app.core.rbac.permissions import Resource
from app.core.trash import TRASH_EXTENSION_POINT
from app.modules.athletes.extensions import (
    DAY_TRAINING,
    FAMILY_COACHES,
    PORTAL_CARD,
    PORTAL_TRAININGS,
    PROFILE_SECTION,
    TIMELINE,
    TRAINING_VISITS,
    DayTrainings,
    ProfileSection,
    TimelineProvider,
    VisitSource,
)
from app.modules.private_training.audit import ENTITIES as AUDIT_ENTITIES
from app.modules.private_training.history import entries as history
from app.modules.private_training.portal import CARD, coming, family_coaches
from app.modules.private_training.router import api, profile_context, web
from app.modules.private_training.seed import seed
from app.modules.private_training.service import (
    PATH,
    PRIVATE,
    day_trainings,
    gives_private,
    held_visits,
    home_today,
)
from app.modules.private_training.summary import summary
from app.modules.private_training.trash import KINDS as TRASH_KINDS

module = ModuleSpec(
    name=PRIVATE,
    label_key="module.private_training",
    package_dir=Path(__file__).parent,
    resources=[
        Resource(PRIVATE, "perm.private_training", "private_training", supports_propose=False)
    ],
    nav=[
        NavItem(
            "nav.private_training",
            PATH,
            "user",
            permission=f"{PRIVATE}.read",
            # After the schedule (28): a phone keeps that one in its bottom bar.
            order=29,
            group="training",
            roles=STAFF_ROLES,
        )
    ],
    home_facts=[
        HomeFact(
            "private_trainings_today",
            "private_training.home.today",
            href=PATH,
            items=home_today,
            permission=f"{PRIVATE}.read",
            icon="user",
            order=6,
        )
    ],
    api_router=api,
    web_router=web,
    models="app.modules.private_training.models",
    depends_on=["athletes", "membership"],
    seed=seed,
    extensions={
        TIMELINE: [TimelineProvider(PRIVATE, history, "training")],
        AUDIT_ENTITY_EXTENSION_POINT: AUDIT_ENTITIES,
        TRASH_EXTENSION_POINT: TRASH_KINDS,
        TRAINING_VISITS: [VisitSource(PRIVATE, held_visits, private=True)],
        DAY_TRAINING: [DayTrainings(gives_private, day_trainings)],
        PORTAL_CARD: [CARD],
        PORTAL_TRAININGS: [coming],
        FAMILY_COACHES: [family_coaches],
        PROFILE_SECTION: [
            ProfileSection(
                key="private_training",
                tab="history",
                label_key="module.private_training",
                template="private_training/_profile.html",
                context=profile_context,
                resource=PRIVATE,
                icon="user",
                order=20,
                summary=summary,
            )
        ],
    },
    audiences=("coach", "athlete"),
)
