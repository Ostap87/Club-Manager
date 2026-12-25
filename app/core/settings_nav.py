"""The map of the settings ("Налаштування", ``/admin``): its sections, core's own pages
and the pages the modules contribute (``ModuleSpec.admin_tabs``).

Every page is an ``AdminTab``: its section (``group``), its place in the section
(``order``), the sentence under its heading (``lead_key``) and whom its settings touch
(``affects``, phrased by ``affects_key``). ``check`` refuses a wrong map when the
application starts; ``build`` lists the pages one administrator may open and ``group``
arranges them by section.
"""

from __future__ import annotations

import logging
from collections.abc import Iterable, Sequence
from dataclasses import dataclass

from sqlalchemy.orm import Session

from app.core.context import Actor
from app.core.modules.registry import AdminTab, ModuleAccess, registry
from app.core.rbac.admin_rights import admin_levels, may_open, module_superadmin_only

log = logging.getLogger("scm.web")

# Sections of the settings, in display order: (key, label key, icon).
ADMIN_GROUPS: tuple[tuple[str, str, str], ...] = (
    ("people", "admin.group.people", "users"),
    ("reference", "admin.group.reference", "tag"),
    ("comms", "admin.group.comms", "send"),
    ("system", "admin.group.system", "server"),
    ("data", "admin.group.data", "download"),
)
GROUP_KEYS: frozenset[str] = frozenset(key for key, _label, _icon in ADMIN_GROUPS)

# So few rare pages of a section are not worth a fold: it would take as much room.
MIN_FOLDED = 2

# Whom a setting touches («Діє на: …»), in the order the words are joined.
AUDIENCES: tuple[str, ...] = ("all", "admins", "coaches", "cabinet", "self")
# Who can lose a module besides the club as a whole (``ModuleSpec.audiences``).
MODULE_AUDIENCES: tuple[str, ...] = ("coach", "athlete")
# The allowed combinations and the locale key of each phrase. ``all`` and ``self`` are
# never combined; any other combination is an error at start-up.
AFFECTS_KEYS: dict[tuple[str, ...], str] = {
    ("all",): "admin.affects.all",
    ("admins",): "admin.affects.admins",
    ("coaches",): "admin.affects.coaches",
    ("cabinet",): "admin.affects.cabinet",
    ("admins", "coaches"): "admin.affects.admins_coaches",
    ("coaches", "cabinet"): "admin.affects.coaches_cabinet",
    ("admins", "cabinet"): "admin.affects.admins_cabinet",
    # ``admin.affects.self`` is the whole sentence «Діє на: лише вас.» of «Мої налаштування».
    ("self",): "admin.affects.only_you",
}


def _ordered(audiences: Iterable[str]) -> tuple[str, ...]:
    given = set(audiences)
    unknown = given - set(AUDIENCES)
    if unknown:
        raise ValueError(f"Unknown audience {sorted(unknown)}")
    return tuple(a for a in AUDIENCES if a in given)


def affects_key(audiences: Iterable[str]) -> str:
    """The locale key of the phrase after «Діє на:» for these audiences."""
    ordered = _ordered(audiences)
    try:
        return AFFECTS_KEYS[ordered]
    except KeyError:
        raise ValueError(f"No phrase for the audiences {ordered}") from None


def valid_affects(audiences: Sequence[str]) -> bool:
    try:
        affects_key(audiences)
    except ValueError:
        return False
    return len(set(audiences)) == len(audiences)


def _cards_opened_too_often(db: Session, actor: Actor) -> bool:
    from app.core import watch

    return actor.club_id is not None and bool(watch.alerts(db, actor.club_id))


CORE_ADMIN_TABS: list[AdminTab] = [
    AdminTab(
        "users",
        "admin.tabs.users",
        "/admin/users",
        "users",
        10,
        "people",
        lead_key="admin.users.lead",
        affects=("admins", "coaches"),
        affects_note_key="admin.users.affects_note",
    ),
    AdminTab(
        "2fa",
        "admin.tabs.2fa",
        "/admin/2fa",
        "lock",
        15,
        "people",
        lead_key="admin.2fa.lead",
        affects=("all",),
        affects_note_key="admin.2fa.affects_note",
        head_affects_note_key="admin.2fa.head_affects_note",
    ),
    AdminTab(
        "permissions",
        "admin.tabs.permissions",
        "/admin/permissions",
        "grid",
        20,
        "people",
        lead_key="admin.permissions.lead",
        affects=("coaches",),
        affects_note_key="admin.permissions.affects_note",
    ),
    # The rights of the administrators (owner's decision Q8): the super-administrator's.
    AdminTab(
        "admin_rights",
        "admin.tabs.admin_rights",
        "/admin/admin-rights",
        "key",
        22,
        "people",
        lead_key="admin.rights.hint",
        affects=("admins",),
        head_only=True,
    ),
    AdminTab(
        "options",
        "admin.tabs.options",
        "/admin/options",
        "settings",
        70,
        "system",
        lead_key="admin.options.lead",
        affects=("all",),
        affects_note_key="admin.options.affects_note",
    ),
    AdminTab(
        "modules",
        "admin.tabs.modules",
        "/admin/modules",
        "toggle",
        72,
        "system",
        lead_key="admin.modules.lead",
        affects=("all",),
        affects_note_key="admin.modules.affects_note",
    ),
    AdminTab(
        "interface",
        "admin.tabs.interface",
        "/admin/interface",
        "eye-off",
        74,
        "system",
        lead_key="admin.interface.lead",
        affects=("coaches",),
        affects_note_key="admin.interface.affects_note",
    ),
    # The change log holds sign-in times, device addresses, old values of personal data
    # and what the administrators did: the super-administrator's alone (spec 4.5).
    AdminTab(
        "audit",
        "admin.tabs.audit",
        "/admin/audit",
        "history",
        78,
        "system",
        lead_key="admin.audit.lead",
        affects=("all",),
        affects_note_key="admin.audit.affects_note",
        head_only=True,
    ),
    # Backups contain every club's data: the super-administrator's alone.
    AdminTab(
        "backups",
        "admin.tabs.backups",
        "/admin/backups",
        "download",
        80,
        "data",
        lead_key="backup.lead",
        affects=("all",),
        affects_note_key="backup.affects_note",
        head_only=True,
    ),
    # Whose cards are opened too often, and what is past its period: the whole club's data.
    AdminTab(
        "personal-data",
        "admin.tabs.personal_data",
        "/admin/personal-data",
        "shield",
        87,
        "data",
        lead_key="personal.lead",
        affects=("admins",),
        affects_note_key="personal.affects_note",
        head_only=True,
        rare=True,
        waiting=_cards_opened_too_often,
    ),
    AdminTab(
        "trash",
        "admin.tabs.trash",
        "/admin/trash",
        "trash",
        88,
        "data",
        lead_key="trash.lead",
        affects=("admins",),
        affects_note_key="trash.affects_note",
    ),
]


def all_tabs() -> list[AdminTab]:
    """Every page of the settings: core's and those of the installed modules."""
    out = list(CORE_ADMIN_TABS)
    for spec in registry.all():
        out.extend(spec.admin_tabs)
    return out


def check(tabs: Sequence[AdminTab] | None = None) -> None:
    """Refuse a wrong map: an unknown section, a page without a lead or an audience, an
    audience without a phrase, a duplicate key or two pages at one place of a section.
    The application factory calls it, so such an application does not start."""
    tabs = all_tabs() if tabs is None else tabs
    keys: set[str] = set()
    places: dict[tuple[str, int], str] = {}
    for tab in tabs:
        if tab.group not in GROUP_KEYS:
            raise RuntimeError(f"Settings page {tab.key}: unknown section {tab.group!r}")
        if not tab.lead_key:
            raise RuntimeError(f"Settings page {tab.key}: lead_key is required")
        if not tab.affects:
            raise RuntimeError(f"Settings page {tab.key}: affects is required")
        if not valid_affects(tab.affects) or "self" in tab.affects:
            raise RuntimeError(f"Settings page {tab.key}: audiences {tab.affects} not allowed")
        if tab.key in keys:
            raise RuntimeError(f"Duplicate settings page {tab.key}")
        keys.add(tab.key)
        place = (tab.group, tab.order)
        if place in places:
            raise RuntimeError(
                f"Settings pages {places[place]} and {tab.key} share order {tab.order} "
                f"in section {tab.group}"
            )
        places[place] = tab.key
    for spec in registry.all():
        if not set(spec.audiences) <= set(MODULE_AUDIENCES):
            raise RuntimeError(f"Module {spec.name}: audiences {spec.audiences} not allowed")


@dataclass(frozen=True)
class AdminTabGroup:
    key: str
    label_key: str
    icon: str
    # Every page of the section: the everyday ones, then the rare ones.
    tabs: tuple[AdminTab, ...]
    # The pages under «Додатково»; empty while there is nothing to fold.
    more: tuple[AdminTab, ...] = ()
    # Keys of the pages with something broken or waiting: never under «Додатково».
    waiting: frozenset[str] = frozenset()

    @property
    def main(self) -> tuple[AdminTab, ...]:
        return tuple(t for t in self.tabs if t not in self.more)

    @property
    def href(self) -> str:
        """The section's first page the user may open."""
        return self.tabs[0].href


def waiting(db: Session, actor: Actor, tabs: Iterable[AdminTab]) -> frozenset[str]:
    """Keys of the rare pages with something broken or waiting now."""

    def asks(tab: AdminTab) -> bool:
        assert tab.waiting is not None
        try:
            return tab.waiting(db, actor)
        except Exception:  # what cannot be asked is rather shown than hidden
            log.exception("The settings page %s could not say whether it waits", tab.key)
            return True

    return frozenset(t.key for t in tabs if t.rare and t.waiting is not None and asks(t))


def group(tabs: Sequence[AdminTab], waiting: frozenset[str] = frozenset()) -> list[AdminTabGroup]:
    """Pages by section, in the order of the sections; empty sections are left out. The
    rare pages of a section come last, folded, except those with something ``waiting``."""
    out = []
    for key, label_key, icon in ADMIN_GROUPS:
        members = tuple(sorted((t for t in tabs if t.group == key), key=lambda t: t.order))
        if not members:
            continue
        more = tuple(t for t in members if t.rare and t.key not in waiting)
        if len(more) < MIN_FOLDED or len(more) == len(members):
            more = ()
        main = tuple(t for t in members if t not in more)
        asked = waiting & {t.key for t in members}
        out.append(AdminTabGroup(key, label_key, icon, main + more, more, asked))
    return out


def current(
    groups: Sequence[AdminTabGroup], key: str | None, path: str
) -> tuple[AdminTabGroup | None, AdminTab | None]:
    """The section and the page being shown: the page the template names (``key``), else
    the one whose address the path is or lies under; the first section if none matches."""
    for g in groups:
        for t in g.tabs:
            if key is not None and t.key == key:
                return g, t
    found: tuple[AdminTabGroup | None, AdminTab | None] = (None, None)
    for g in groups:
        for t in g.tabs:
            if path == t.href or path.startswith(t.href + "/"):
                found = (g, t)
    if found[0] is None and groups:
        return groups[0], None
    return found


def find(tabs: Sequence[AdminTab], key: str) -> AdminTab | None:
    """The page ``key`` among ``tabs`` (the select's ``/admin/go?to=<key>``)."""
    return next((t for t in tabs if t.key == key), None)


# Head-only addresses outside the settings map: the first page of setup (the whole
# installation; settings specification 2.8).
_HEAD_ONLY_ELSEWHERE: tuple[str, ...] = ("/setup/storage",)


def head_only_path(path: str) -> bool:
    """Whether the address is one only the super-administrator opens: a ``head_only``
    page (or anything under it), a module page about the whole installation, or the place
    of the files. Its 403 page says so instead of the general hint."""
    prefixes = [t.href for t in all_tabs() if t.head_only]
    prefixes.extend(_HEAD_ONLY_ELSEWHERE)
    if module_superadmin_only(path):
        return True
    return any(path == p or path.startswith(p + "/") for p in prefixes)


def build(db: Session, actor: Actor) -> list[AdminTab]:
    """The pages this administrator may open, by ``order``: a module's pages only while
    the module is on, a ``head_only`` page for the super-administrator only."""
    assert actor.club_id is not None
    access = ModuleAccess(db, actor.club_id)
    levels = admin_levels(db, actor)

    def listed(tab: AdminTab) -> bool:
        if tab.head_only and not actor.is_superadmin:
            return False
        return may_open(levels, tab.href, actor.is_superadmin)

    tabs = [t for t in CORE_ADMIN_TABS if listed(t)]
    for spec in registry.all():
        if access.is_enabled(spec.name, actor.role):
            tabs.extend(t for t in spec.admin_tabs if listed(t))
    return sorted(tabs, key=lambda t: t.order)
