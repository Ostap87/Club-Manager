"""Coaches write to the administrator of the installation from the program (owner's
decision of 19.12.2026): a short form, the message is stored in the program for the
super-administrator, whose name, address and role the page never shows. Nothing is mailed
(decision of 20.12.2026); the super-administrator reads the messages at
``/contact-admin/inbox`` (their own menu entry) and, while the notifications module is on,
gets an in-app notice of each (``AdminContactReceived``).

Always on and never hidden: a club's administrator cannot close the coaches' way to the
administrator of the installation."""

from pathlib import Path

from app.core.modules.registry import ModuleSpec, NavItem
from app.modules.admin_contact.router import api, web
from app.modules.admin_contact.service import COACH_ROLES, INBOX_PATH, PATH

module = ModuleSpec(
    name="admin_contact",
    label_key="module.admin_contact",
    package_dir=Path(__file__).parent,
    nav=[
        NavItem(
            "nav.admin_contact",
            PATH,
            "mail",
            order=96,
            hideable=False,
            group="comms",
            bar_label_key="nav.admin_contact.short",
            club_roles=COACH_ROLES,
        ),
        NavItem(
            "nav.admin_contact_inbox",
            INBOX_PATH,
            "inbox",
            order=97,
            hideable=False,
            group="comms",
            superadmin_only=True,
        ),
    ],
    api_router=api,
    web_router=web,
    models="app.modules.admin_contact.models",
    toggleable=False,
)
