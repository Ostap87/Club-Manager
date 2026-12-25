"""Absence notices: "I will not come" from the personal cabinet, for one training or for
several days, with a reason. The coach reads it by the name on the marking sheet; it
marks nobody."""

from pathlib import Path

from app.core.audit.labels import AUDIT_ENTITY_EXTENSION_POINT
from app.core.modules.registry import HomeFact, ModuleSpec
from app.modules.absence.audit import ENTITIES as AUDIT_ENTITIES
from app.modules.absence.router import (
    api,
    card_out,
    home_today,
    portal_card,
    training_action,
    web,
)
from app.modules.absence.service import MODULE, expected_since, reasons
from app.modules.athletes.extensions import (
    EXPECTED,
    PORTAL_CARD,
    PORTAL_TRAINING,
    ExpectedSource,
    PortalCard,
)
from app.modules.attendance.extensions import ABSENCE_NOTICE, AbsenceNotice
from app.modules.attendance.service import ATTENDANCE

module = ModuleSpec(
    name=MODULE,
    label_key="module.absence",
    package_dir=Path(__file__).parent,
    home_facts=[
        HomeFact(
            "absence_today",
            "absence.home.today",
            href="/absences",
            items=home_today,
            permission=f"{ATTENDANCE}.read",
            icon="clock",
            order=6,
        )
    ],
    api_router=api,
    web_router=web,
    models="app.modules.absence.models",
    depends_on=["athletes", "groups", "attendance", "portal"],
    requires=("portal", "groups", "attendance"),
    extensions={
        AUDIT_ENTITY_EXTENSION_POINT: AUDIT_ENTITIES,
        ABSENCE_NOTICE: [AbsenceNotice(reasons)],
        EXPECTED: [ExpectedSource(expected_since)],
        PORTAL_CARD: [
            PortalCard(
                key="absence",
                label_key="absence.portal.title",
                template="absence/_portal.html",
                context=portal_card,
                icon="calendar",
                order=8,
                section=PORTAL_TRAINING,
                training=training_action,
                out=card_out,
            )
        ],
    },
    audiences=("coach", "athlete"),
)
