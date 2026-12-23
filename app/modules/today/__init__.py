"""Today module: the coach's page for a phone, the first tab of «Відвідуваність». The
trainings of the day with the private ones, what to know about each athlete before it
starts, quick actions and the scanner. It keeps nothing of its own: the marking sheet and
the marks are the attendance module's, the badges come through ``athlete.flags``, the
actions through ``training.action``."""

from pathlib import Path

from app.core.models import STAFF_ROLES
from app.core.modules.registry import (
    HOME_PAGE_EXTENSION_POINT,
    HomePage,
    ModuleSpec,
    NavItem,
    Tour,
    UiElement,
)
from app.modules.attendance.extensions import TAB, AttendanceTab
from app.modules.attendance.marking import ROOT
from app.modules.attendance.service import ATTENDANCE
from app.modules.attendance.tours import SHEET_STEPS
from app.modules.today.router import api, web
from app.modules.today.service import PATH, UI_START, starts_here, tab_sheet, tab_shown, useful

module = ModuleSpec(
    tours=[
        Tour(
            key="today.training",
            path=f"{PATH}/training",
            title_key="attendance.tour.sheet.title",
            permission=f"{ATTENDANCE}.read",
            steps=SHEET_STEPS,
        )
    ],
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
            # Found as the tab «Сьогодні»; an entry of the menu again for whoever has
            # «Відвідуваність» hidden.
            tab_of=ROOT,
            useful=useful,
        )
    ],
    # The start page is a part of the interface like any other: a default for all the
    # coaches and an exception for one (Settings -> What coaches see).
    ui_elements=[UiElement(UI_START, "today.ui.start", parent=f"nav:{PATH}")],
    api_router=api,
    web_router=web,
    extensions={
        HOME_PAGE_EXTENSION_POINT: [HomePage(roles=("coach",), href=PATH, when=starts_here)],
        TAB: [AttendanceTab("today", "nav.today", PATH, when=tab_shown, sheet=tab_sheet)],
    },
    audiences=("coach",),
    area="training",
)
