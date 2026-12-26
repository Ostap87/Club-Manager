"""Mail module ("Пошта"): a work mailbox (Gmail, Outlook, ukr.net, i.ua or any IMAP/SMTP
server) connected by a user of the club. Messages are synced in the background, read in
a three-pane page (HTML sanitized and shown in a sandboxed frame), answered and sent
through a queue. A mailbox is private to its owner until shared with chosen users
(read or write). Messages are linked to athletes and helpers by address. The program
keeps its copies of the letters for the club's mail retention (90 days by default) and
never deletes anything on the mail server."""

from pathlib import Path

from app.core.attention import ATTENTION_EXTENSION_POINT
from app.core.audit.labels import AUDIT_ENTITY_EXTENSION_POINT
from app.core.jobs import JOB_EXTENSION_POINT
from app.core.mailer import BROKEN_MAILBOXES_EXTENSION_POINT
from app.core.modules.registry import BodyLimit, DashboardWidget, ModuleSpec, NavItem
from app.core.options import CLUB_OPTION_EXTENSION_POINT
from app.core.rbac.permissions import Resource
from app.core.web.release import APIRouter
from app.modules.athletes.extensions import PROFILE_SECTION, ProfileSection
from app.modules.mail.attention import SOURCES as ATTENTION_SOURCES
from app.modules.mail.audit import ENTITIES as AUDIT_ENTITIES
from app.modules.mail.fake import install_demo_if_enabled
from app.modules.mail.jobs import JOBS
from app.modules.mail.options import OPTIONS
from app.modules.mail.router import (
    api,
    install_template_globals,
    profile_section,
    web,
    widget_context,
)
from app.modules.mail.seed import seed
from app.modules.mail.service import RESOURCE, broken_mailboxes
from app.modules.mail.settings import mail_env


def _startup() -> None:
    install_template_globals()
    if install_demo_if_enabled() is not None:
        import logging

        logging.getLogger(__name__).warning(
            "Mail: the in-memory demo server is used instead of IMAP/SMTP (SCM_MAIL_FAKE_SERVER)"
        )


api_router = APIRouter()
api_router.include_router(api)

module = ModuleSpec(
    name="mail",
    label_key="module.mail",
    package_dir=Path(__file__).parent,
    # A letter with its attachments (SCM_MAIL_MAX_SEND_MB).
    body_limits=(BodyLimit("/mail/compose", lambda _settings: mail_env().max_send_mb),),
    resources=[
        Resource(
            RESOURCE,
            "perm.mail",
            "mail",
            supports_propose=False,
            level_labels=(("read", "mail.level_perm.read"), ("write", "mail.level_perm.write")),
        )
    ],
    nav=[NavItem("nav.mail", "/mail", "mail", f"{RESOURCE}.read", order=73, group="comms")],
    widgets=[
        DashboardWidget(
            key="mail_unread",
            label_key="mail.widget.title",
            template="mail/_widget.html",
            context=widget_context,
            permission=f"{RESOURCE}.read",
            order=44,
        )
    ],
    api_router=api_router,
    web_router=web,
    models="app.modules.mail.models",
    depends_on=["athletes"],
    seed=seed,
    on_startup=_startup,
    extensions={
        ATTENTION_EXTENSION_POINT: ATTENTION_SOURCES,
        AUDIT_ENTITY_EXTENSION_POINT: AUDIT_ENTITIES,
        JOB_EXTENSION_POINT: JOBS,
        CLUB_OPTION_EXTENSION_POINT: OPTIONS,
        BROKEN_MAILBOXES_EXTENSION_POINT: [broken_mailboxes],
        PROFILE_SECTION: [
            ProfileSection(
                key="mail",
                tab="contact",
                label_key="mail.profile.title",
                template="mail/_profile.html",
                context=profile_section,
                resource=RESOURCE,
                icon="mail",
                order=40,
            )
        ],
    },
    audiences=("coach",),
)
