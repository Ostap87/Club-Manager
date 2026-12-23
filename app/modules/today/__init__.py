"""Today module: the coach's page for a phone. The trainings of the day, the marks of one
training a tap per athlete, what to know about each athlete before it starts, and quick
actions. It keeps nothing of its own: the marks are the attendance module's, the badges
come through ``athlete.flags``, the actions through ``training.action``."""

from pathlib import Path

from app.core.models import STAFF_ROLES
from app.core.modules.registry import (
    HOME_PAGE_EXTENSION_POINT,
    HomePage,
    ModuleSpec,
    NavItem,
    UiElement,
)
from app.modules.attendance.service import ATTENDANCE
from app.modules.today.router import api, web
from app.modules.today.service import PATH, UI_START, starts_here

module = ModuleSpec(
    name="today",
    label_key="module.today",
    package_dir=Path(__file__).parent,
    depends_on=["athletes", "attendance"],
    requires=("attendance",),
    nav=[
        NavItem(
            "nav.today",
            PATH,
            "check",
            permission=f"{ATTENDANCE}.read",
            order=29,
            group="training",
            roles=STAFF_ROLES,
            role_order=(("coach", 1),),
        )
    ],
    # The start page is a part of the interface like any other: a default for all the
    # coaches and an exception for one (Settings -> What coaches see).
    ui_elements=[UiElement(UI_START, "today.ui.start", parent=f"nav:{PATH}")],
    api_router=api,
    web_router=web,
    extensions={
        HOME_PAGE_EXTENSION_POINT: [HomePage(roles=("coach",), href=PATH, when=starts_here)]
    },
    audiences=("coach",),
    area="athletes",
)
