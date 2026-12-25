"""Attendance module: fast session marking, history, profile statistics, report columns;
QR attendance: the athletes' personal codes and the entrance devices that scan them."""

from pathlib import Path

from app.core.attention import ATTENTION_EXTENSION_POINT
from app.core.audit.labels import AUDIT_ENTITY_EXTENSION_POINT
from app.core.modules.registry import (
    HOME_PAGE_EXTENSION_POINT,
    TOPBAR_PANEL_EXTENSION_POINT,
    AdminTab,
    DashboardWidget,
    HomeAction,
    HomeFact,
    HomePage,
    ModuleSpec,
    NavItem,
)
from app.core.options import CLUB_OPTION_EXTENSION_POINT
from app.core.rbac.permissions import Resource
from app.core.trash import TRASH_EXTENSION_POINT
from app.core.web.release import APIRouter
from app.modules.athletes.extensions import (
    ENTRY_CODE,
    PORTAL_CARD,
    PROFILE_SECTION,
    TRAINING_COUNT,
    TRAINING_VISITS,
    ProfileSection,
    TrainingCounter,
    VisitSource,
)
from app.modules.attendance import widgets
from app.modules.attendance.attention import SOURCES as ATTENTION_SOURCES
from app.modules.attendance.audit import ENTITIES as AUDIT_ENTITIES
from app.modules.attendance.entry_code import ENTRY
from app.modules.attendance.events import AttendanceRecorded, AttendanceScanned
from app.modules.attendance.handlers import AttendanceChangeHandler
from app.modules.attendance.options import OPTIONS
from app.modules.attendance.picture_routes import my_api
from app.modules.attendance.portal import CARD as PORTAL
from app.modules.attendance.qr import SCAN
from app.modules.attendance.qr_routes import DEVICES_PATH, install_log_mask
from app.modules.attendance.reports import EXTENSION
from app.modules.attendance.reports import KINDS as REPORT_KINDS
from app.modules.attendance.router import api, web
from app.modules.attendance.scan_routes import PANEL, SCANNER_PATH, starts_here
from app.modules.attendance.seed import seed
from app.modules.attendance.service import ATTENDANCE, present_visits, trainings_since
from app.modules.attendance.summary import summary as block_summary
from app.modules.attendance.tours import TOURS
from app.modules.attendance.trash import KINDS as TRASH_KINDS

__all__ = ["AttendanceRecorded", "AttendanceScanned", "module"]

# ``qr_routes`` has put its routes on ``api`` by now; the cabinet's address is not under it.
api_root = APIRouter()
api_root.include_router(api)
api_root.include_router(my_api)

module = ModuleSpec(
    tours=list(TOURS),
    name="attendance",
    label_key="module.attendance",
    package_dir=Path(__file__).parent,
    depends_on=["athletes", "portal"],
    resources=[
        Resource(ATTENDANCE, "perm.attendance", "attendance"),
        Resource(
            SCAN,
            "perm.attendance.scan",
            "attendance",
            on_off=True,
            level_labels=(
                ("none", "perm.attendance.scan.no"),
                ("write", "perm.attendance.scan.yes"),
            ),
        ),
    ],
    nav=[
        NavItem(
            "nav.attendance",
            "/attendance",
            "check",
            permission=f"{ATTENDANCE}.read",
            order=30,
            group="training",
            allow=(r"(/api/v1)?/attendance/scan(/clubs)?",),
            # A coach marks attendance far more often than anything else.
            role_order=(("coach", 1),),
        ),
        # One place decides who has the scanner, the right; so the entry is not hidden
        # separately, and it stays when «Відвідуваність» is hidden from a coach.
        NavItem(
            "nav.scanner",
            SCANNER_PATH,
            "scan",
            permission=f"{SCAN}.create",
            order=31,
            group="training",
            role_order=(("coach", 6),),
            hideable=False,
            section=False,
        ),
    ],
    widgets=[
        DashboardWidget(
            key="attendance_overview",
            label_key="attendance.widget.title",
            template="attendance/_widget.html",
            context=widgets.overview,
            permission=f"{ATTENDANCE}.read",
            order=30,
        )
    ],
    home_actions=[
        HomeAction("attendance.home.mark", "/attendance", "check", f"{ATTENDANCE}.create", order=10)
    ],
    home_facts=[
        HomeFact(
            "trainings_today",
            "attendance.home.today",
            href="/attendance/sessions",
            count=widgets.sessions_today,
            permission=f"{ATTENDANCE}.read",
            widget="attendance_overview",
            icon="calendar",
            order=10,
        )
    ],
    admin_tabs=[
        AdminTab(
            "attendance_devices",
            "attendance.devices.title",
            DEVICES_PATH,
            "id-badge",
            58,
            lead_key="attendance.devices.hint",
            affects=("admins", "coaches"),
            rare=True,
        )
    ],
    # ``qr_routes`` put the QR pages on these routers, the device's own (public) ones too.
    api_router=api_root,
    web_router=web,
    on_startup=install_log_mask,
    models="app.modules.attendance.models",
    seed=seed,
    extensions={
        ATTENTION_EXTENSION_POINT: ATTENTION_SOURCES,
        AUDIT_ENTITY_EXTENSION_POINT: AUDIT_ENTITIES,
        CLUB_OPTION_EXTENSION_POINT: OPTIONS,
        TRASH_EXTENSION_POINT: TRASH_KINDS,
        PORTAL_CARD: [PORTAL],
        ENTRY_CODE: [ENTRY],
        TOPBAR_PANEL_EXTENSION_POINT: [PANEL],
        HOME_PAGE_EXTENSION_POINT: [
            HomePage(roles=("coach",), href=SCANNER_PATH, when=starts_here)
        ],
        "change.handler": [AttendanceChangeHandler()],
        "report.extension": [EXTENSION],
        "report.kind": REPORT_KINDS,
        TRAINING_COUNT: [TrainingCounter(ATTENDANCE, trainings_since)],
        TRAINING_VISITS: [VisitSource(ATTENDANCE, present_visits)],
        PROFILE_SECTION: [
            ProfileSection(
                key="attendance",
                tab="training",
                label_key="attendance.profile.title",
                template="attendance/_profile.html",
                context=widgets.profile,
                resource=ATTENDANCE,
                icon="calendar",
                order=20,
                summary=block_summary,
            )
        ],
    },
    audiences=("coach", "athlete"),
)
