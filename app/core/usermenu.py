"""The user menu of the top bar: the user's own entries and the user's photo.

Stage 2, task A fills this module. The final behaviour: the trigger at the right end of
the top bar shows the user's avatar (and, on a wide screen, the name and the role) and
opens a menu with, in this order: the user's own profile (the menu entries registered
with ``NavItem(place="user")`` that the user may see), the personal settings, the club's
settings (administrators only), the theme, help on this page (a phone only), the manual,
the entry that installs the program on the device, and signing out. ``build`` returns the
entries that are links for this user on this page (the theme control, the install entry
and the sign-out form are drawn by ``core/partials/_user_menu.html`` itself); a user who
still has to change a temporary password gets none. ``photo`` asks the contributions to
``USER_AVATAR_EXTENSION_POINT`` of the modules enabled for the user (the profiles module)
for the address of the user's photo; without one the avatar shows initials.
"""

from __future__ import annotations

import logging
from collections.abc import Callable
from dataclasses import dataclass

from sqlalchemy.orm import Session

from app.core import clock
from app.core.context import Actor, ClubContext
from app.core.i18n import Translator
from app.core.models import User
from app.core.rbac.service import PermissionService

log = logging.getLogger("scm.web")

USER_AVATAR_EXTENSION_POINT = "user.avatar"
SETTINGS_HREF = "/account/settings"
# The tabs of the personal settings: the page of the settings and "password and security".
SETTINGS_PATHS = (SETTINGS_HREF, "/account/password", "/account/2fa")
CLUB_SETTINGS_HREF = "/admin"
ADMIN_CHANGES = "/admin/changes"
MANUAL_HREF = "/help"


@dataclass(frozen=True)
class UserAvatar:
    """A module's contribution to ``USER_AVATAR_EXTENSION_POINT``: ``url(db, ctx)``
    returns the address of the photo of the signed-in user (``ctx.actor``), or None when
    the user has none. The first enabled contribution that returns an address is used."""

    url: Callable[[Session, ClubContext], str | None]


@dataclass(frozen=True)
class UserMenuItem:
    """One link of the menu; ``key`` is its ``data-user-menu-item`` ("profile",
    "settings", "club-settings", "manual")."""

    key: str
    label: str  # translated
    icon: str
    href: str
    active: bool = False  # the current page


def build(
    db: Session, actor: Actor, perms: PermissionService, t: Translator, path: str
) -> list[UserMenuItem]:
    """The links of the user menu for this user on the page ``path``; the template
    context has them as ``user_menu``."""
    # Imported here: the templating module imports this one.
    from app.core.web.templating import nav_active, visible_nav_items

    user = db.get(User, actor.user_id) if actor.user_id else None
    if user is None or user.must_change_password or actor.club_id is None:
        return []
    items = [
        UserMenuItem("profile", t.gettext(i.label_key), i.icon, i.href, nav_active(path, i.href))
        for i in sorted(visible_nav_items(db, actor, perms), key=lambda i: (i.order, i.href))
        if i.place == "user"
    ]
    on_settings = any(nav_active(path, href) for href in SETTINGS_PATHS)
    items.append(
        UserMenuItem(
            "settings", t.gettext("nav.my_settings"), "sliders", SETTINGS_HREF, on_settings
        )
    )
    if actor.is_admin:
        on_admin = nav_active(path, CLUB_SETTINGS_HREF) and not nav_active(path, ADMIN_CHANGES)
        items.append(
            UserMenuItem(
                "club-settings",
                t.gettext("nav.club_settings"),
                "settings",
                CLUB_SETTINGS_HREF,
                on_admin,
            )
        )
    items.append(
        UserMenuItem(
            "manual", t.gettext("manual.title"), "book", MANUAL_HREF, nav_active(path, MANUAL_HREF)
        )
    )
    return items


def photo(db: Session, actor: Actor) -> str | None:
    """The address of the user's own photo, or None (initials are shown); the template
    context has it as ``user_photo``."""
    from app.core.modules.registry import ModuleAccess, registry

    if not actor.user_id or actor.club_id is None:
        return None
    access = ModuleAccess(db, actor.club_id)
    ctx: ClubContext | None = None
    for name, item in registry.extensions(USER_AVATAR_EXTENSION_POINT):
        if not isinstance(item, UserAvatar) or not access.is_enabled(name, actor.role):
            continue
        try:
            if ctx is None:
                ctx = clock.club_context(db, actor.club_id, actor)
            url = item.url(db, ctx)
        except Exception:  # a broken photo must not take the page away
            log.exception("The user photo of module %s failed", name)
            continue
        if url:
            return url
    return None
