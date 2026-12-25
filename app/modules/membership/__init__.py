"""Membership module: plans, athletes' memberships with their freeze periods, payments
and debts."""

from pathlib import Path

from app.core.attention import ATTENTION_EXTENSION_POINT
from app.core.audit.labels import AUDIT_ENTITY_EXTENSION_POINT
from app.core.jobs import JOB_EXTENSION_POINT, ScheduledJob, session_job
from app.core.modules.registry import (
    AdminTab,
    DashboardWidget,
    HomeAction,
    ModuleSpec,
    NavItem,
    UiElement,
)
from app.core.options import CLUB_OPTION_EXTENSION_POINT
from app.core.rbac.permissions import Resource
from app.core.retention import KEEP_EXTENSION_POINT
from app.core.trash import TRASH_EXTENSION_POINT
from app.modules.athletes.extensions import (
    EXPECTED,
    FAMILY_PANEL,
    FLAGS,
    MEMBER_CLUB_DATA,
    PAUSES,
    PORTAL_CARD,
    PROFILE_SECTION,
    SELECTION_LINKS,
    TIMELINE,
    ExpectedSource,
    FlagProvider,
    PauseSource,
    ProfileSection,
    SelectionLink,
    TimelineProvider,
)
from app.modules.membership import history, widgets
from app.modules.membership.attention import SOURCES as ATTENTION_SOURCES
from app.modules.membership.audit import ENTITIES as AUDIT_ENTITIES
from app.modules.membership.events import (
    MembershipExpiring,
    PaymentDetailsChanged,
    PaymentRecorded,
)
from app.modules.membership.expected import expected_since
from app.modules.membership.family_discount import CARD as PORTAL_FAMILY
from app.modules.membership.family_discount import panel_context
from app.modules.membership.handlers import (
    MembershipChangeHandler,
    MembershipFreezeChangeHandler,
)
from app.modules.membership.jobs import daily_check
from app.modules.membership.listing import UI_FILTER_CLUB, UI_FILTER_PLAN, UI_TAB
from app.modules.membership.options import OPTIONS
from app.modules.membership.pauses import pause_days
from app.modules.membership.payment_details import CLUB_DETAILS, DETAILS, RIGHT
from app.modules.membership.payment_routes import STAFF_PAGE
from app.modules.membership.portal import CARD as PORTAL
from app.modules.membership.portal import DETAILS as PORTAL_DETAILS
from app.modules.membership.portal import HISTORY as PORTAL_HISTORY
from app.modules.membership.profile_summary import summary as block_summary
from app.modules.membership.renewals import CREATE, RenewalsChangeHandler
from app.modules.membership.reports import EXTENSION
from app.modules.membership.reports import KINDS as REPORT_KINDS
from app.modules.membership.retention import KEEP as RETENTION_KEEP
from app.modules.membership.router import api_router, web_router
from app.modules.membership.seed import seed
from app.modules.membership.service import MEMBERSHIP, PAYMENT, debt_flags
from app.modules.membership.trainings import sheet_flags
from app.modules.membership.trash import KINDS as TRASH_KINDS

__all__ = [
    "MembershipExpiring",
    "PaymentDetailsChanged",
    "PaymentRecorded",
    "daily_check",
    "module",
]

module = ModuleSpec(
    name="membership",
    label_key="module.membership",
    package_dir=Path(__file__).parent,
    depends_on=["athletes"],
    resources=[
        Resource(MEMBERSHIP, "perm.membership", "membership"),
        Resource(PAYMENT, "perm.membership.payment", "membership", supports_propose=False),
        Resource(
            DETAILS,
            "perm.membership.details",
            "membership",
            on_off=True,
            admin_right="admin.payment_details",
            level_labels=(
                ("none", "perm.membership.details.no"),
                ("write", "perm.membership.details.yes"),
            ),
        ),
    ],
    nav=[
        NavItem(
            "nav.membership",
            "/membership",
            "wallet",
            permission=f"{MEMBERSHIP}.read",
            order=50,
            group="athletes",
            # The administrator looks at payments before attendance.
            role_order=(("admin", 20),),
            allow=(r"(/api/v1)?/membership/payment-details",),  # by a right of its own
        ),
        # For those who were given the right: an administrator has the page in the settings.
        NavItem(
            "membership.pay.title",
            STAFF_PAGE,
            "document",
            permission=RIGHT,
            order=51,
            group="athletes",
            roles=("coach",),
            hideable=False,
            section=False,
        ),
    ],
    widgets=[
        DashboardWidget(
            key="membership_overview",
            label_key="membership.widget.title",
            template="membership/_widget.html",
            context=widgets.overview,
            permission=f"{MEMBERSHIP}.read",
            order=50,
        )
    ],
    home_actions=[
        HomeAction(
            "membership.home.new", "/membership/new", "wallet", f"{MEMBERSHIP}.create", order=30
        )
    ],
    admin_tabs=[
        AdminTab(
            "membership_plans",
            "membership.plans.title",
            "/admin/membership-plans",
            "wallet",
            52,
            lead_key="membership.plans.hint",
            affects=("all",),
            affects_note_key="membership.plans.affects_note",
        ),
        AdminTab(
            "membership_discounts",
            "membership.discount.title",
            "/admin/membership-discounts",
            "wallet",
            53,
            lead_key="membership.discount.lead",
            affects=("all",),
            affects_note_key="membership.discount.affects_note",
        ),
        AdminTab(
            "payment_details",
            "membership.pay.title",
            "/admin/payment-details",
            "document",
            71,  # after the club's general settings
            group="system",
            lead_key="membership.pay.lead",
            affects=("cabinet",),
            affects_note_key="membership.pay.affects_note",
        ),
    ],
    ui_elements=[
        *(
            UiElement(UI_TAB + t, f"membership.tab.{t}")
            for t in ("expiring", "expired", "used_up", "upcoming", "debtors", "all")
        ),
        UiElement(UI_FILTER_CLUB, "membership.filter.club"),
        UiElement(UI_FILTER_PLAN, "membership.ui.plan_filter"),
    ],
    api_router=api_router,
    web_router=web_router,
    models="app.modules.membership.models",
    seed=seed,
    extensions={
        TIMELINE: [
            TimelineProvider(MEMBERSHIP, history.terms, "membership"),
            TimelineProvider(PAYMENT, history.money, "payment", money=True),
        ],
        AUDIT_ENTITY_EXTENSION_POINT: AUDIT_ENTITIES,
        ATTENTION_EXTENSION_POINT: ATTENTION_SOURCES,
        TRASH_EXTENSION_POINT: TRASH_KINDS,
        KEEP_EXTENSION_POINT: RETENTION_KEEP,
        PORTAL_CARD: [PORTAL, PORTAL_DETAILS, PORTAL_FAMILY, PORTAL_HISTORY],
        MEMBER_CLUB_DATA: [CLUB_DETAILS],
        PAUSES: [PauseSource(MEMBERSHIP, pause_days)],
        EXPECTED: [ExpectedSource(expected_since, required=True)],
        JOB_EXTENSION_POINT: [
            ScheduledJob(
                "membership.daily_check",
                session_job(daily_check),
                {"hour": 6, "minute": 10},
                "Publish MembershipExpiring for memberships ending in 7 days",
                min_interval_seconds=3600,
                same_day=True,
            )
        ],
        "change.handler": [
            MembershipChangeHandler(),
            MembershipFreezeChangeHandler(),
            RenewalsChangeHandler(),
        ],
        SELECTION_LINKS: [
            SelectionLink(
                "renew",
                "membership.renewals.selected",
                "/membership/renewals/selected",
                CREATE,
                icon="restore",
                order=70,
                proposes=True,
            )
        ],
        CLUB_OPTION_EXTENSION_POINT: OPTIONS,
        "report.extension": [EXTENSION],
        "report.kind": REPORT_KINDS,
        # Trainings left, on the attendance sheet only; a debt, on the page "Today" only.
        FLAGS: [
            FlagProvider(MEMBERSHIP, sheet_flags, training_only=True),
            FlagProvider(PAYMENT, debt_flags, today_only=True),
        ],
        FAMILY_PANEL: [
            ProfileSection(
                key="family_discount",
                label_key="membership.family.title",
                template="membership/_family_panel.html",
                context=panel_context,
                resource=MEMBERSHIP,
                icon="wallet",
            )
        ],
        PROFILE_SECTION: [
            ProfileSection(
                key="membership",
                tab="training",
                label_key="membership.profile.title",
                template="membership/_profile.html",
                context=widgets.profile,
                resource=MEMBERSHIP,
                icon="wallet",
                order=10,
                summary=block_summary,
            )
        ],
    },
    audiences=("coach", "athlete"),
)
