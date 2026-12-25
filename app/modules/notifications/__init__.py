"""Notifications module: reminder rules (birthdays, tournaments, expiring documents,
membership debts, custom dates), delivery over Telegram, e-mail and in-app, a delivery
log with retries, and each user's own notification settings."""

from pathlib import Path

from app.core.attention import ATTENTION_EXTENSION_POINT
from app.core.audit.labels import AUDIT_ENTITY_EXTENSION_POINT
from app.core.auth.reset_channels import RESET_CHANNEL_EXTENSION_POINT
from app.core.jobs import JOB_EXTENSION_POINT
from app.core.mailer import MAILER_EXTENSION_POINT
from app.core.models import STAFF_ROLES
from app.core.modules.registry import (
    TOPBAR_EXTENSION_POINT,
    AdminTab,
    DashboardWidget,
    ModuleSpec,
    NavItem,
    TopbarItem,
)
from app.core.rbac.permissions import Resource
from app.core.trash import TRASH_NOTICE_EXTENSION_POINT
from app.core.web.release import APIRouter
from app.modules.notifications import (
    admin_contact_notice,
    appointees_notice,
    payment_details_notice,
    trash_notice,
)
from app.modules.notifications.attention import SOURCES as ATTENTION_SOURCES
from app.modules.notifications.audit import ENTITIES as AUDIT_ENTITIES
from app.modules.notifications.cabinet_router import api as cabinet_api
from app.modules.notifications.cabinet_router import cabinet_unread
from app.modules.notifications.cabinet_router import web as cabinet_web
from app.modules.notifications.delivery import NOTIFICATIONS_HANDLER, session_notice_reach
from app.modules.notifications.jobs import JOBS
from app.modules.notifications.jobs import on_startup as _jobs_startup
from app.modules.notifications.outgoing import MAILER
from app.modules.notifications.reset_channel import RESET_CHANNEL
from app.modules.notifications.router import ME_TAB, PROFILE_TAB, api, web
from app.modules.notifications.seed import seed
from app.modules.notifications.service import NOTIFICATION, unread_for
from app.modules.notifications.telegram import TELEGRAM_UPDATE_HANDLER
from app.modules.notifications.widgets import upcoming


def on_startup() -> None:
    _jobs_startup()
    # Core's notice of a coach's helpers left without him (``AppointerLeft``).
    appointees_notice.subscribe()
    # A coach's message to the administrator of the installation (``AdminContactReceived``).
    admin_contact_notice.subscribe()
    # An administrator changed where people pay the club (``PaymentDetailsChanged``).
    payment_details_notice.subscribe()


web_router = APIRouter()
web_router.include_router(cabinet_web)  # "/my/notifications" before the staff's routes
web_router.include_router(web)
api_router = APIRouter()
api_router.include_router(cabinet_api)
api_router.include_router(api)

module = ModuleSpec(
    name="notifications",
    label_key="module.notifications",
    package_dir=Path(__file__).parent,
    # portal: the personal cabinets, whose accounts get their own notices (ownership).
    depends_on=["athletes", "portal"],
    resources=[
        # Reminder rules. Every user always sees their own inbox and settings.
        Resource(NOTIFICATION, "perm.notification", "notifications", supports_propose=False),
    ],
    nav=[
        NavItem(
            "nav.notifications",
            "/notifications",
            "bell",
            order=80,
            group="comms",
            roles=STAFF_ROLES,
        ),
        NavItem(
            "nav.my_notifications",
            "/my/notifications",
            "bell",
            order=8,
            hideable=False,
            section=False,
            roles=("athlete",),
            paths=("/api/v1/my/notifications",),
            count=cabinet_unread,
        ),
    ],
    widgets=[
        DashboardWidget(
            key="notifications_upcoming",
            label_key="notifications.widget.title",
            template="notifications/_widget.html",
            context=upcoming,
            order=35,
        )
    ],
    admin_tabs=[
        AdminTab(
            "notifications",
            "notifications.admin.tab",
            "/admin/notifications",
            "bell",
            65,
            "comms",
            lead_key="notifications.admin.lead",
            affects=("all",),
            affects_note_key="notifications.admin.affects_note",
        ),
        AdminTab(
            "club_mail",
            "notifications.mail.tab",
            "/admin/club-mail",
            "mail",
            66,
            "comms",
            lead_key="notifications.mail.lead",
            affects=("all",),
            affects_note_key="notifications.mail.affects_note",
        ),
    ],
    api_router=api_router,
    web_router=web_router,
    models="app.modules.notifications.models",
    on_startup=on_startup,
    seed=seed,
    extensions={
        ATTENTION_EXTENSION_POINT: ATTENTION_SOURCES,
        AUDIT_ENTITY_EXTENSION_POINT: AUDIT_ENTITIES,
        JOB_EXTENSION_POINT: JOBS,
        # The single getUpdates consumer hands every bot update to these handlers.
        TELEGRAM_UPDATE_HANDLER: [NOTIFICATIONS_HANDLER],
        # The core's own letters (password reset) go out through the club's mail.
        MAILER_EXTENSION_POINT: [MAILER],
        # ...and the reset link also to the Telegram chat the person linked.
        RESET_CHANNEL_EXTENSION_POINT: [RESET_CHANNEL],
        # Core removes deleted records unannounced never: it asks whom the notice reaches.
        TRASH_NOTICE_EXTENSION_POINT: [trash_notice.reach],
        # Whom a notice about a changed training would reach (asked by the groups
        # module, which this one does not depend on: hence the key as text).
        "groups.session_notice": [session_notice_reach],
        PROFILE_TAB: [ME_TAB],
        # Bell with the unread in-app count next to the user card.
        TOPBAR_EXTENSION_POINT: [
            TopbarItem(
                "notifications",
                "/notifications",
                "bell",
                "nav.notifications",
                unread_for,
                roles=STAFF_ROLES,
            )
        ],
    },
    audiences=("coach", "athlete"),
)
