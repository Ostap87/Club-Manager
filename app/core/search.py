"""Search from any page: the entities a user can search and the extension point modules
register them through.

Stage 2, task B fills this module. The final behaviour: the dialog of the top bar (Ctrl+K)
searches one entity at a time. A module registers a ``SearchEntity`` through
``extensions={SEARCH_EXTENSION_POINT: [...]}``; core adds its own two (users, the manual)
as ``CORE_ENTITIES`` and never imports a module. ``scopes_for`` returns the entities this
user may search, by ``order``: the role is allowed, the module is enabled for the role,
the section is not hidden, the permission is held. ``GET /search?scope=<key>&q=<text>``
checks the same on every request and answers 403 for a scope the user is not offered;
every entity's ``search`` returns only what the viewer may see.

Until task B: nothing is registered, ``scopes_for`` returns nothing, and the search box is
the athletes module's quick search (``core/partials/_search.html`` wraps it).
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass

from sqlalchemy.orm import Session

from app.core.context import Actor, ClubContext
from app.core.models import STAFF_ROLES
from app.core.rbac.service import PermissionService

SEARCH_EXTENSION_POINT = "search.entity"

# A locale key, or a function that picks one for the viewer (the athletes' placeholder
# names the phone only for those who may read contacts).
TextKey = str | Callable[[PermissionService], str]


@dataclass(frozen=True)
class SearchRow:
    """One result. Every text is ready to show (translated, already scoped)."""

    title: str
    href: str
    subtitle: str = ""  # parts joined by " · "
    image: str | None = None  # address of a thumbnail
    initials: str = ""  # shown when there is no image
    icon: str | None = None  # an icon tile instead of an avatar
    color: str | None = None  # a dot of this colour instead of an avatar
    badge: str = ""  # a muted badge on the right


@dataclass(frozen=True)
class SearchPage:
    """What an entity found: the first rows, how many there are in all, and where the
    whole list is (None: the entity has no page with all of them)."""

    rows: list[SearchRow]
    total: int
    more_href: str | None = None


@dataclass(frozen=True)
class SearchEntity:
    """A kind of thing the search can look for ("athletes", "tournaments")."""

    key: str  # the value of ``scope``; unique
    label_key: str  # the text of the pill
    icon: str  # the default leading icon of a row
    # (db, ctx, perms, query, limit) -> the rows the viewer may see.
    search: Callable[[Session, ClubContext, PermissionService, str, int], SearchPage]
    # Read permission needed; None: any allowed role.
    permission: str | None = None
    admin_only: bool = False
    # UI key of the section ("nav:/athletes"): while it is hidden from the user, the
    # entity is not offered.
    nav: str | None = None
    placeholder_key: TextKey = ""
    hint_key: TextKey = ""  # shown under the minimum of characters
    empty_key: TextKey = ""  # a tip under "nothing found"; empty: no tip
    min_chars: int = 2
    order: int = 100
    roles: tuple[str, ...] = STAFF_ROLES


# The entities of core itself (task B: users, the manual), like ``CORE_TOURS``.
CORE_ENTITIES: tuple[SearchEntity, ...] = ()


def scopes_for(db: Session, actor: Actor, perms: PermissionService) -> list[SearchEntity]:
    """The entities this user may search, in their order; the template context has them
    as ``search_scopes``. Nothing until task B registers the entities."""
    return []
