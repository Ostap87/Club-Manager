"""Telegram hub ("Telegram"): the club's channels and groups (posts with templates,
scheduled posts, edits), private conversations with the bot linked to athletes,
guardians, helpers and users, and broadcasts to people with a linked Telegram account.
Uses the notifications module's bot and its single ``getUpdates`` loop (extension point
``telegram.update_handler``)."""

from pathlib import Path

from app.core.attention import ATTENTION_EXTENSION_POINT
from app.core.audit.labels import AUDIT_ENTITY_EXTENSION_POINT
from app.core.jobs import JOB_EXTENSION_POINT
from app.core.modules.registry import (
    AdminTab,
    BodyLimit,
    DashboardWidget,
    ModuleSpec,
    NavItem,
)
from app.core.rbac.permissions import Resource
from app.core.web.release import APIRouter
from app.modules.athletes.extensions import PROFILE_SECTION, ProfileSection
from app.modules.notifications.telegram import TELEGRAM_CHAT_CLOSED, TELEGRAM_UPDATE_HANDLER
from app.modules.telegram_hub.attention import SOURCES as ATTENTION_SOURCES
from app.modules.telegram_hub.audit import ENTITIES as AUDIT_ENTITIES
from app.modules.telegram_hub.jobs import JOBS
from app.modules.telegram_hub.router import api, profile_section, web, widget_context
from app.modules.telegram_hub.seed import seed
from app.modules.telegram_hub.service import RESOURCE
from app.modules.telegram_hub.settings import hub_settings
from app.modules.telegram_hub.updates import HANDLER, chat_blocked, on_startup

api_router = APIRouter()
api_router.include_router(api)

module = ModuleSpec(
    name="telegram_hub",
    label_key="module.telegram_hub",
    package_dir=Path(__file__).parent,
    # A post with a photo or a document (SCM_TELEGRAM_HUB_MAX_UPLOAD_MB).
    body_limits=(BodyLimit("/telegram/posts", lambda _settings: hub_settings().max_upload_mb),),
    # Needs notifications (bot token, update loop), checked at run time instead of
    # ``depends_on``: an installation may leave notifications out of SCM_MODULES.
    resources=[
        Resource(
            RESOURCE,
            "perm.telegram",
            "telegram_hub",
            supports_propose=False,
            level_labels=(
                ("read", "telegram_hub.level_perm.read"),
                ("write", "telegram_hub.level_perm.write"),
            ),
        )
    ],
    nav=[NavItem("nav.telegram", "/telegram", "send", f"{RESOURCE}.read", order=74, group="comms")],
    widgets=[
        DashboardWidget(
            key="telegram_unread",
            label_key="telegram_hub.widget.title",
            template="telegram_hub/_widget.html",
            context=widget_context,
            permission=f"{RESOURCE}.read",
            order=45,
        )
    ],
    admin_tabs=[
        AdminTab(
            "telegram",
            "telegram_hub.admin.tab",
            "/admin/telegram",
            "send",
            67,
            "comms",
            lead_key="telegram_hub.admin.lead",
            affects=("all",),
        )
    ],
    api_router=api_router,
    web_router=web,
    models="app.modules.telegram_hub.models",
    seed=seed,
    on_startup=on_startup,
    extensions={
        ATTENTION_EXTENSION_POINT: ATTENTION_SOURCES,
        AUDIT_ENTITY_EXTENSION_POINT: AUDIT_ENTITIES,
        JOB_EXTENSION_POINT: JOBS,
        TELEGRAM_CHAT_CLOSED: [chat_blocked],
        TELEGRAM_UPDATE_HANDLER: [HANDLER],
        PROFILE_SECTION: [
            ProfileSection(
                key="telegram",
                tab="contact",
                label_key="telegram_hub.profile.title",
                template="telegram_hub/_profile.html",
                context=profile_section,
                resource=RESOURCE,
                icon="send",
                order=20,
            )
        ],
    },
    audiences=("coach",),
    requires=("notifications",),
)
