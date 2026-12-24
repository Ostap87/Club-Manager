"""Search from any page: the entities a user can search and the extension point modules
register them through.

The dialog of the top bar (Ctrl+K) searches one entity at a time. A module registers a
``SearchEntity`` through ``extensions={SEARCH_EXTENSION_POINT: [...]}``; core adds its own
two (users, the manual) as ``CORE_ENTITIES`` and never imports a module. ``scopes_for``
returns the entities this user may search, by ``order``: the role is allowed, the module
is enabled for the role, the section is not hidden, the permission is held.
``GET /search?scope=<key>&q=<text>`` (``app.core.web.search``) checks the same on every
request and answers 403 for a scope the user is not offered; every entity's ``search``
returns only what the viewer may see, at most ``limit`` rows.

An entity's ``search`` gets no translator: the rows carry ready text, so it takes
``translator()`` (the installation's language, as the pages use).
"""

from __future__ import annotations

from collections.abc import Callable, Iterable
from dataclasses import dataclass
from urllib.parse import quote

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.config import get_settings
from app.core.context import Actor, ClubContext
from app.core.help import chapters
from app.core.i18n import Translator, get_translator
from app.core.models import STAFF_ROLES, User, UserClub
from app.core.modules.registry import ModuleAccess, registry
from app.core.names import fold_name
from app.core.rbac.service import PermissionService
from app.core.ui import hidden_ui, module_hidden

SEARCH_EXTENSION_POINT = "search.entity"

LIMIT = 8  # rows a request shows
MAX_QUERY = 100  # characters of the query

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

    def placeholder(self, perms: PermissionService) -> str:
        return text_key(self.placeholder_key, perms)

    def hint(self, perms: PermissionService) -> str:
        return text_key(self.hint_key, perms)

    def empty(self, perms: PermissionService) -> str:
        return text_key(self.empty_key, perms)


def text_key(key: TextKey, perms: PermissionService) -> str:
    """The locale key of a text of an entity for this viewer ("" for none)."""
    return key(perms) if callable(key) else key


# ---- helpers for the entities ------------------------------------------------------------


def translator() -> Translator:
    """The language the pages are shown in."""
    return get_translator(get_settings().default_locale)


def words(query: str) -> list[str]:
    """The words of a query, folded the way ``matches`` compares them."""
    return fold_name(query).split()


def matches(terms: Iterable[str], *texts: str | None) -> bool:
    """Every word is part of one of the texts, in any case and with any apostrophe
    (``fold_name``). Compared in Python: SQLite lowers ASCII letters only, so ``ilike``
    misses Cyrillic."""
    hay = fold_name(" ".join(t for t in texts if t))
    return all(t in hay for t in terms)


def initials(name: str) -> str:
    """Up to two letters of a name for an avatar without a picture."""
    return "".join(part[:1] for part in name.split()[:2]).upper()


# ---- the entities of core ----------------------------------------------------------------


def _users(
    db: Session, ctx: ClubContext, perms: PermissionService, query: str, limit: int
) -> SearchPage:
    """The accounts of the club, as the administrator's list of users has them."""
    t = translator()
    terms = words(query)
    stmt = (
        select(User, UserClub.club_role)
        .join(UserClub, UserClub.user_id == User.id)
        .where(UserClub.club_id == ctx.club_id, User.deleted_at.is_(None))
        .order_by(User.display_name, User.id)
    )
    if not ctx.actor.is_superadmin:
        # The super-administrator is never shown to anyone else (owner's decision Q8).
        stmt = stmt.where(User.is_superadmin.is_(False))
    hits = [
        (u, role)
        for u, role in db.execute(stmt).all()
        if matches(terms, u.display_name, u.username, u.email)
    ]
    rows = [
        SearchRow(
            title=u.display_name or u.username,
            href=f"/admin/users/{u.id}",
            # The super-administrator's role is never shown.
            subtitle=u.username
            if u.is_superadmin
            else f"{t.gettext(f'role.{role}')} · {u.username}",
            initials=initials(u.display_name or u.username),
            badge="" if u.is_active else t.gettext("admin.users.inactive"),
        )
        for u, role in hits[:limit]
    ]
    return SearchPage(rows, len(hits))


def _help(
    db: Session, ctx: ClubContext, perms: PermissionService, query: str, limit: int
) -> SearchPage:
    """The chapters of the manual this person may read (as ``/help?q=`` finds them)."""
    shown = chapters.visible_chapters(db, ctx.actor, perms, translator().lang)
    hits = chapters.search(shown, query)
    rows = [
        SearchRow(title=c.title, href=c.href, subtitle=chapters.snippet(c, query), icon="book")
        for c in hits[:limit]
    ]
    return SearchPage(rows, len(hits), f"/help?q={quote(query)}")


# The entities of core itself, like ``CORE_TOURS``.
CORE_ENTITIES: tuple[SearchEntity, ...] = (
    SearchEntity(
        key="users",
        label_key="search.users.label",
        icon="user",
        search=_users,
        admin_only=True,
        placeholder_key="search.users.placeholder",
        hint_key="search.users.hint",
        order=80,
    ),
    SearchEntity(
        key="help",
        label_key="search.help.label",
        icon="book",
        search=_help,
        placeholder_key="search.help.placeholder",
        hint_key="search.help.hint",
        order=90,
    ),
)


# ---- who may search what -----------------------------------------------------------------


def _registered() -> list[tuple[str | None, SearchEntity]]:
    """Every entity with the module that registered it (None: core), by ``order``."""
    found: list[tuple[str | None, SearchEntity]] = [(None, e) for e in CORE_ENTITIES]
    found += [
        (name, item)
        for name, item in registry.extensions(SEARCH_EXTENSION_POINT)
        if isinstance(item, SearchEntity)
    ]
    return sorted(found, key=lambda pair: pair[1].order)


def scopes_for(db: Session, actor: Actor, perms: PermissionService) -> list[SearchEntity]:
    """The entities this user may search, in their order; the template context has them
    as ``search_scopes``. Nothing for an account of an athlete, nor while the password
    must be changed."""
    if actor.club_id is None or actor.role is None or not actor.user_id:
        return []
    user = db.get(User, actor.user_id)
    if user is None or user.must_change_password:
        return []
    role = actor.role.value
    access = ModuleAccess(db, actor.club_id)
    hidden = hidden_ui(db, actor)
    offered: list[SearchEntity] = []
    keys: set[str] = set()
    for module, entity in _registered():
        if entity.key in keys or role not in entity.roles:
            continue
        if entity.admin_only and not actor.is_admin:
            continue
        if module is not None and (
            not access.is_enabled(module, actor.role) or module_hidden(db, actor, module)
        ):
            continue
        if entity.nav is not None and entity.nav in hidden:
            continue
        if entity.permission is not None and not perms.can(entity.permission):
            continue
        keys.add(entity.key)
        offered.append(entity)
    return offered


def default_scope(scopes: list[SearchEntity]) -> SearchEntity | None:
    """The entity chosen the first time: the athletes when offered, else the first."""
    return next((e for e in scopes if e.key == "athletes"), scopes[0] if scopes else None)
