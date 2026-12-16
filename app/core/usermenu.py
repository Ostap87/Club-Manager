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

Until task A: no entries and no photo; the user block at the bottom of the sidebar is
unchanged and the macro ``user_menu()`` draws nothing.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass

from sqlalchemy.orm import Session

from app.core.context import Actor, ClubContext
from app.core.i18n import Translator
from app.core.rbac.service import PermissionService

USER_AVATAR_EXTENSION_POINT = "user.avatar"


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
    context has them as ``user_menu``. Nothing until task A builds the menu."""
    return []


def photo(db: Session, actor: Actor) -> str | None:
    """The address of the user's own photo, or None (initials are shown); the template
    context has it as ``user_photo``. None until task A collects the contributions."""
    return None
