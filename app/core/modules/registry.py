"""Pluggable module registry.

Each module package exposes ``module: ModuleSpec`` in its ``__init__``. Core discovers
modules from the ``SCM_MODULES`` setting by dotted path and never imports a module
directly. A module that is not installed contributes nothing: no routes, models,
migrations, navigation, permissions, events or dashboard widgets.
"""

from __future__ import annotations

import importlib
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING, Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.db import read_once
from app.core.models import ModuleSetting, Role
from app.core.rbac.permissions import Resource, resources
from app.core.web.release import APIRouter

if TYPE_CHECKING:
    from app.core.config import Settings
    from app.core.context import Actor, ClubContext
    from app.core.rbac.service import PermissionService


@dataclass(frozen=True)
class NavItem:
    label_key: str
    href: str
    icon: str
    # Permission needed to see the entry (e.g. "athlete.core.read"); None = any member.
    permission: str | None = None
    order: int = 100
    admin_only: bool = False
    # False: the administrator cannot hide the entry (home page, own profile).
    hideable: bool = True
    # More path prefixes of this section that are refused while the entry is hidden, for
    # routes that do not live under ``href`` (e.g. "/api/v1/athlete-shares").
    paths: tuple[str, ...] = ()
    # Regular expressions of paths that stay reachable although the entry is hidden,
    # because other sections show them (e.g. athlete photos in attendance lists).
    allow: tuple[str, ...] = ()
    # Menu group the entry belongs to (see ``NAV_GROUPS`` in app.core.web.nav); empty:
    # a top-level entry.
    group: str = ""
    # Shorter label used inside the group, where the group's name gives the context.
    child_label_key: str | None = None
    # Shorter label for the phone's bottom bar only, where a long name does not fit in
    # two lines; the menu always shows the whole name.
    bar_label_key: str | None = None
    # Position for one role when it differs from ``order``: (("coach", 5),).
    role_order: tuple[tuple[str, int], ...] = ()
    # False: an extra page of a module that mostly lives on other pages (regalia on the
    # athlete profile). Hiding the entry hides that page only, never the whole module.
    section: bool = True
    # Roles the entry is for ("athlete" for the personal cabinet); empty: every role.
    roles: tuple[str, ...] = ()
    # Roles in the club (``ClubRole`` values: "head_coach", "assistant"...) the entry is
    # for, when the tier says too little: a coach with the administrator's powers has the
    # tier "admin" and is still a coach. Empty: every role.
    club_roles: tuple[str, ...] = ()
    # True: only the super-administrator sees the entry (pages of the whole installation).
    # The label never names that role.
    superadmin_only: bool = False
    # A number shown next to the entry (unread messages...); 0 shows nothing.
    count: Callable[[Session, ClubContext], int] | None = None
    # Where the entry is shown: "sidebar" (the menu) or "user" (the user menu of the top
    # bar: the user's own profile). Either way it stays a registered entry of the module:
    # its paths, ``ui_key`` and ``section_keys()`` do not change.
    place: str = "sidebar"
    # False: a top-level entry that takes no place in the phone's bottom bar (its four
    # places are for daily work); the menu shows it all the same.
    bar: bool = True
    # Asked for the signed-in user: False leaves the entry out while its page has nothing
    # to say (a page of the cabinet without a card). Not a right: the page still answers.
    shown: Callable[[Session, ClubContext], bool] | None = None
    # ``href`` of another entry this page is a tab of ("/attendance" for "/today"). The menu
    # shows that one instead, and marks it as the current page here too; the entry itself
    # is shown only to those who do not have the other one. Its ``ui_key`` stays: hiding it
    # takes the tab away.
    tab_of: str = ""
    # Asked for the entry on every page, so it must be cheap (the rights and switches the
    # page has already read are given): False leaves out an entry that would open an empty
    # page for this person whatever they do (a page that collects what other sections hold,
    # for a person with none of them). It is no access rule: the address still answers.
    useful: Callable[[Session, Actor, PermissionService, ModuleAccess], bool] | None = None

    @property
    def ui_key(self) -> str:
        return f"nav:{self.href}"

    def order_for(self, role: str) -> int:
        return dict(self.role_order).get(role, self.order)


@dataclass(frozen=True)
class BodyLimit:
    """A route of the module whose request may be larger than the installation allows
    everywhere else (``app.core.web.body_limit``): a package, a letter with attachments,
    a form with two files.

    ``path`` is the whole path as the route is written, parameters included
    ("/athletes/{athlete_id}/edit", "/api/v1/exchange/import/preview"). ``files_mb`` says
    how many megabytes the files of one request may have together, for the settings of
    this installation; the core adds the room for the other fields of the form. A value
    below the installation's own limit changes nothing: the larger of the two counts."""

    path: str
    files_mb: Callable[[Settings], float]


@dataclass(frozen=True)
class PagesInTurn:
    """Pages many people open at the same moment (``app.core.web.in_turn``): ``path`` and
    everything under it, except what is under one of ``besides``. Not for a page that may
    wait for another server: the next ones would wait with it."""

    path: str
    besides: tuple[str, ...] = ()


@dataclass(frozen=True)
class UiElement:
    """A part of the interface the administrator can hide from non-admin users.

    ``paths`` are request path prefixes (web pages and API) refused with 404 while the
    element is hidden; elements without paths are enforced by the module itself (e.g. a
    filter whose parameter is ignored). Hiding ``parent`` hides the element too.
    """

    key: str
    label_key: str
    paths: tuple[str, ...] = ()
    parent: str | None = None
    allow: tuple[str, ...] = ()  # regular expressions of paths exempt from ``paths``


@dataclass(frozen=True)
class DashboardWidget:
    key: str
    template: str
    # The template's ``ctx``; {} hides the widget for this user. A true "warning" in it
    # says the block needs attention (the home page then does not call the day quiet).
    context: Callable[[Session, ClubContext], dict[str, Any]]
    permission: str | None = None
    order: int = 100
    admin_only: bool = False
    # The administrator's right (``app.core.rbac.admin_rights``) the widget needs to be
    # offered at all, at "read"; implies ``admin_only``.
    admin_right: str | None = None
    # Offered to the super-administrator only (the installation's own matters).
    superadmin_only: bool = False
    width: int = 1  # grid columns spanned (1-3)
    label_key: str | None = None  # name in Settings -> Interface (None: not hideable)
    # Shown on a new user's dashboard; False: the user switches it on in "customise".
    default_on: bool = True
    # Name in the user's own widget list when ``label_key`` is not set (admin-only
    # widgets are not in Settings -> Interface). Neither label: always shown.
    pick_label_key: str | None = None

    @property
    def ui_key(self) -> str:
        return f"widget:{self.key}"

    @property
    def choice_label_key(self) -> str | None:
        return self.label_key or self.pick_label_key


@dataclass(frozen=True)
class HomeAction:
    """A shortcut on the home page ("Сьогодні"): what the user does most often."""

    label_key: str
    href: str
    icon: str
    # Needed to use it; "propose" is enough (the form then sends a proposal).
    permission: str | None = None
    order: int = 100
    # One line under the title of the tile (hidden on a phone); None: no caption.
    caption_key: str | None = None
    # A number in the corner of the tile (things waiting for this action); it scopes by
    # ``ctx`` like every counter. None or 0: no number.
    count: Callable[[Session, ClubContext], int] | None = None


@dataclass(frozen=True)
class FactItem:
    """One name of a ``HomeFact``, when more than its text and link is to be shown."""

    text: str
    href: str | None = None
    # Why it does not count today ("cancelled: ..."): shown crossed out with this note.
    off: str = ""


@dataclass(frozen=True)
class HomeFact:
    """A number worth knowing today, shown on the home page while it is not zero.

    Either ``count`` or ``items``: the people (or things) behind the number as
    ``(text, link)`` pairs or ``FactItem``, one per person; then the count is their number and the
    first few are named. A link the viewer cannot open is ``None`` (plain text). Both
    functions return only what the viewer may see (they scope by ``ctx``).

    ``widget`` names the dashboard widget that shows the same in full: hiding that
    widget from a user (Settings -> Interface) hides the fact too."""

    key: str
    label_key: str
    href: str | None = None
    count: Callable[[Session, ClubContext], int] | None = None
    items: Callable[[Session, ClubContext], Sequence[tuple[str, str | None] | FactItem]] | None = (
        None
    )
    permission: str | None = None  # read permission needed to see the fact
    widget: str | None = None
    icon: str = "info"
    tone: str = "accent"  # accent | warning | danger | success
    order: int = 100


@dataclass(frozen=True)
class TourStep:
    """One hint of a guided tour. ``target``: the element it is about, named by its
    ``data-guide`` attribute in the template (``data-guide="athletes-add"``); a step
    whose element is not on the page for this user is left out. None: a card in the
    middle of the page."""

    title_key: str
    text_key: str
    target: str | None = None


@dataclass(frozen=True)
class Tour:
    """A few hints shown one by one on the page ``path`` (exact match): by themselves
    the first time a user opens it, and again from the help button. See app.core.tours."""

    key: str  # "athletes.list"
    path: str
    title_key: str  # its name in the help dialog
    steps: tuple[TourStep, ...]
    roles: tuple[str, ...] = ()  # empty: every role
    admin_only: bool = False
    permission: str | None = None  # needed to be offered the tour
    order: int = 100


HOME_PAGE_EXTENSION_POINT = "home.page"


@dataclass(frozen=True)
class HomePage:
    """Where "/" takes the users of some roles instead of the dashboard (an athlete goes
    to the personal cabinet). Contributed through
    ``extensions={HOME_PAGE_EXTENSION_POINT: [...]}``; the first enabled one is used
    (``app.core.start_page``)."""

    roles: tuple[str, ...]
    href: str
    # Asked for each person: False leaves them on the dashboard (a setting, a missing
    # right). None: always.
    when: Callable[[Session, ClubContext], bool] | None = None


TOPBAR_EXTENSION_POINT = "topbar.item"
TOPBAR_PANEL_EXTENSION_POINT = "topbar.panel"

ACTOR_ROLE_LABEL_EXTENSION_POINT = "core.actor_role_label"

# ``callable(session, actors) -> {user id: locale key}``: how the roles of people of one
# club are named in the user menu, on the user's profile page and in the administrator's
# list of users, when a module knows better than "role.<value>" (the portal tells a
# parent's account from the athlete's own). Asked for all the people of a page at once;
# the first key wins.
ActorRoleLabel = Callable[[Session, "Sequence[Actor]"], Mapping[str, str]]


def actor_role_labels(session: Session, actors: Sequence[Actor]) -> list[str]:
    """The locale keys naming the actors' roles, in the same order: none for the
    super-administrator (the owner decided it is never shown); else the first key a module
    contributes through ``core.actor_role_label``; else ``role.<club role>``
    (``role.<tier>`` without one)."""
    ask = [a for a in actors if not a.is_superadmin and a.user_id]
    found: dict[str, str] = {}
    for _module, labels in registry.extensions(ACTOR_ROLE_LABEL_EXTENSION_POINT):
        found = {**labels(session, ask), **found} if ask else found

    def name(actor: Actor) -> str:
        if actor.is_superadmin:
            return ""
        if key := found.get(actor.user_id or ""):
            return key
        if actor.club_role is not None:
            return f"role.{actor.club_role.value}"
        return f"role.{actor.role.value}" if actor.role is not None else ""

    return [name(a) for a in actors]


def actor_role_label(session: Session, actor: Actor) -> str:
    """:func:`actor_role_labels` of one person."""
    return actor_role_labels(session, [actor])[0]


@dataclass(frozen=True)
class TopbarItem:
    """Icon button next to the user card and in the narrow-screen header (e.g. a bell).

    Contributed through ``extensions={TOPBAR_EXTENSION_POINT: [...]}``; shown only while the
    module is enabled for the user's role. ``count`` (e.g. unread items) becomes a badge.
    """

    key: str
    href: str
    icon: str
    label_key: str
    count: Callable[[Session, ClubContext], int] | None = None
    order: int = 100
    # Roles the button is for; empty: every role.
    roles: tuple[str, ...] = ()


@dataclass(frozen=True)
class TopbarPanel:
    """A template of a module right beside the club's mark in the top bar, on every page
    (e.g. the QR code for the entrance in the personal cabinet).

    Contributed through ``extensions={TOPBAR_PANEL_EXTENSION_POINT: [...]}``; shown only
    while the module is enabled for the user's role. ``context`` runs on every page, error
    pages too: it must only read. What it returns is ``panel`` in the template; None: the
    panel is not shown.
    """

    key: str
    template: str
    context: Callable[[Session, ClubContext], dict[str, Any] | None]
    order: int = 100
    # Roles the panel is for; empty: every role.
    roles: tuple[str, ...] = ()


@dataclass(frozen=True)
class AdminTab:
    """A page of the settings ("Налаштування"): core's own (``app.core.settings_nav``)
    or contributed by a module (e.g. discipline settings). ``lead_key`` and ``affects``
    are required: a tab without them stops the application at start-up
    (``settings_nav.check``)."""

    key: str
    label_key: str
    href: str
    icon: str
    order: int = 100
    # Section of the settings the page is shown in: "people" (users and rights),
    # "reference" (reference data), "comms" (communication), "system" or "data"
    # (backups and data). An unknown section is refused at start-up.
    group: str = "reference"
    # One or two sentences under the heading of the page.
    lead_key: str = ""
    # Whom the page's settings touch: audience keys of ``settings_nav.AUDIENCES``.
    affects: tuple[str, ...] = ()
    # An optional sentence after the audience.
    affects_note_key: str | None = None
    # The sentence the super-administrator reads instead of ``affects_note_key`` (it may
    # speak about the super-administrator, whom nobody else is shown).
    head_affects_note_key: str | None = None
    # Listed for the super-administrator only (the route keeps its own check).
    head_only: bool = False
    # The heading when it must differ from the tab's label.
    title_key: str | None = None
    # A page opened rarely (a list filled in once): it is under «Додатково» of its section.
    rare: bool = False
    # Asked for a ``rare`` page on every page of the settings, so it must be cheap: True
    # while something on it is broken or waits, and the page then stands among the everyday
    # ones (``app.core.attention.waits`` answers from an ``AttentionSource``).
    waiting: Callable[[Session, Actor], bool] | None = None


@dataclass
class ModuleSpec:
    name: str
    label_key: str
    package_dir: Path
    resources: list[Resource] = field(default_factory=list)
    nav: list[NavItem] = field(default_factory=list)
    widgets: list[DashboardWidget] = field(default_factory=list)
    home_actions: list[HomeAction] = field(default_factory=list)
    home_facts: list[HomeFact] = field(default_factory=list)
    tours: list[Tour] = field(default_factory=list)
    admin_tabs: list[AdminTab] = field(default_factory=list)
    api_router: APIRouter | None = None
    web_router: APIRouter | None = None
    models: str | None = None  # dotted path of the models module (for metadata/migrations)
    depends_on: list[str] = field(default_factory=list)
    on_startup: Callable[[], None] | None = None  # e.g. subscribe to domain events
    seed: Callable[[Session, ClubContext, int], None] | None = None  # demo data generator
    toggleable: bool = True  # False: always on (e.g. dashboard)
    # Named extension points: other modules (or core) collect contributions by name,
    # e.g. "report.dataset", "athlete.profile_section". See ModuleRegistry.extensions().
    extensions: dict[str, list[Any]] = field(default_factory=dict)
    # Parts of the module's pages the administrator can hide (Settings -> Interface).
    ui_elements: list[UiElement] = field(default_factory=list)
    # Path prefixes an account of an athlete (or a parent) may open: "/my". Everything
    # else is refused for that role, whatever the route itself checks.
    athlete_paths: tuple[str, ...] = ()
    # The page "Розділи програми" (settings specification 4.2). Which audience switches
    # the function has: a subset of ("coach", "athlete").
    audiences: tuple[str, ...] = ()
    # Functions that must be on for this one to work (not ``depends_on``, which is an
    # installation dependency).
    requires: tuple[str, ...] = ()
    # Group on that page: athletes, training, competitions, comms, data, club, service. Empty: the
    # group of the first menu entry, else "service" (``function_area``).
    area: str = ""
    # One sentence about what the function is for. Empty: ``module.<name>.about``.
    about_key: str = ""
    # Routes that take a larger request body than the default (see ``BodyLimit``).
    body_limits: tuple[BodyLimit, ...] = ()
    # Pages of which only a few are worked on at once (see ``PagesInTurn``).
    in_turn: tuple[PagesInTurn, ...] = ()

    def __post_init__(self) -> None:
        if not self.about_key:
            self.about_key = f"module.{self.name}.about"

    @property
    def function_area(self) -> str:
        if self.area:
            return self.area
        return next((n.group for n in self.nav if n.group), "service")

    def all_ui_elements(self) -> list[UiElement]:
        """Hideable nav entries and widgets, then the module's own elements."""
        out = [
            UiElement(n.ui_key, n.label_key, (n.href, f"/api/v1{n.href}", *n.paths), allow=n.allow)
            for n in self.nav
            if n.hideable and n.href != "/"
        ]
        out += [UiElement(w.ui_key, w.label_key) for w in self.widgets if w.label_key]
        return out + list(self.ui_elements)

    def section_keys(self) -> tuple[str, ...]:
        """Keys of the menu entries when the whole module is a hideable section: every
        entry can be hidden. With all of them hidden the module behaves as switched off
        for that user (all its routes, widgets and contributions to other pages)."""
        entries = [n for n in self.nav if n.section]
        if not entries or not all(n.hideable and n.href != "/" for n in entries):
            return ()
        return tuple(n.ui_key for n in entries)

    @property
    def templates_dir(self) -> Path | None:
        d = self.package_dir / "templates"
        return d if d.is_dir() else None

    @property
    def migrations_dir(self) -> Path | None:
        d = self.package_dir / "migrations"
        return d if d.is_dir() else None

    @property
    def locale_dir(self) -> Path | None:
        d = self.package_dir / "locale"
        return d if d.is_dir() else None


class ModuleRegistry:
    def __init__(self) -> None:
        self._modules: dict[str, ModuleSpec] = {}
        # Grows with every ``load``: what somebody computed from the modules is old then.
        self.generation = 0

    def load(self, paths: list[str]) -> None:
        self.generation += 1
        self._modules.clear()
        resources.clear()
        for path in paths:
            pkg = importlib.import_module(path)
            spec = getattr(pkg, "module", None)
            if not isinstance(spec, ModuleSpec):
                raise RuntimeError(f"{path} does not expose `module: ModuleSpec`")
            if spec.name in self._modules:
                raise RuntimeError(f"Duplicate module name {spec.name}")
            self._modules[spec.name] = spec
        for spec in self._modules.values():
            missing = [d for d in spec.depends_on if d not in self._modules]
            if missing:
                raise RuntimeError(f"Module {spec.name} requires missing modules: {missing}")
            if spec.models:
                importlib.import_module(spec.models)
            for res in spec.resources:
                resources.register(res)
        check_requires(self._modules)

    def all(self) -> list[ModuleSpec]:
        return list(self._modules.values())

    def get(self, name: str) -> ModuleSpec | None:
        return self._modules.get(name)

    def extensions(self, point: str) -> list[tuple[str, Any]]:
        """All contributions to a named extension point as (module name, item) pairs,
        in module load order. Callers filter by ModuleAccess for the current club."""
        return [
            (m.name, item) for m in self._modules.values() for item in m.extensions.get(point, [])
        ]

    def __contains__(self, name: object) -> bool:
        return name in self._modules


def check_requires(modules: dict[str, ModuleSpec]) -> None:
    """At start-up: the needs between the installed functions have no cycle
    (``ModuleAccess.is_enabled`` follows them). A need that is not installed is skipped:
    ``requires`` is not an installation dependency (telegram_hub runs without
    notifications); a unit test checks the names against every module of the program."""
    done: set[str] = set()

    def visit(name: str, path: tuple[str, ...]) -> None:
        if name in path:
            cycle = " -> ".join((*path[path.index(name) :], name))
            raise RuntimeError(f"Function requirements form a cycle: {cycle}")
        if name in done:
            return
        for need in modules[name].requires:
            if need in modules:
                visit(need, (*path, name))
        done.add(name)

    for name in modules:
        visit(name, ())


registry = ModuleRegistry()

# The audience switches of a function (``ModuleSpec.audiences``) and the stored role of each.
AUDIENCES = (Role.COACH.value, Role.ATHLETE.value)
CABINET = "portal"  # the personal cabinet: every cabinet switch needs it


class ModuleAccess:
    """Resolves per-club and per-role module toggles stored in ``module_setting``.

    The one place that knows how the switches combine (settings specification 4.2): a
    function works when its club switch is on, every function it ``requires`` works for
    the club, and, for a role among its ``audiences``, the switch of that role is on; a
    cabinet switch also needs the personal cabinet on for cabinets. A role the function
    has no switch for follows the club switch (a stored row of it is ignored), and a base
    function (``toggleable=False``) is always on."""

    def __init__(self, session: Session, club_id: str) -> None:
        self.session = session
        self.club_id = club_id
        self._cache: dict[tuple[str, str], bool] | None = None

    def _load(self) -> dict[tuple[str, str], bool]:
        if self._cache is None:
            self._cache = read_once(self.session, ("module_setting", self.club_id), self._read)
        return self._cache

    def _read(self) -> dict[tuple[str, str], bool]:
        rows = self.session.scalars(
            select(ModuleSetting).where(ModuleSetting.club_id == self.club_id)
        )
        return {(r.module, r.role): r.enabled for r in rows}

    def stored(self, module: str, role: str) -> bool:
        """The switch as stored (default on), whatever the other switches say."""
        return self._load().get((module, role), True)

    def missing(self, module: str) -> list[str]:
        """Needed functions (``requires``) that do not work for the club. A need that is
        not installed is no need (``requires`` is not an installation dependency)."""
        spec = registry.get(module)
        if spec is None:
            return []
        return [r for r in spec.requires if r in registry and not self.is_enabled(r)]

    def is_enabled(self, module: str, role: Role | str | None = None) -> bool:
        spec = registry.get(module)
        if spec is None:
            return False
        if not spec.toggleable:
            return True
        if not self.stored(module, "*") or self.missing(module):
            return False
        role = str(role) if role is not None else None
        if role is None or role == Role.ADMIN.value or role not in spec.audiences:
            return True
        if not self.stored(module, role):
            return False
        if role == Role.ATHLETE.value and module != CABINET and CABINET in registry:
            return self.is_enabled(CABINET, Role.ATHLETE)
        return True

    def set(self, module: str, role: str, enabled: bool) -> None:
        row = self.session.scalar(
            select(ModuleSetting).where(
                ModuleSetting.club_id == self.club_id,
                ModuleSetting.module == module,
                ModuleSetting.role == role,
            )
        )
        if row is None:
            row = ModuleSetting(club_id=self.club_id, module=module, role=role, enabled=enabled)
            self.session.add(row)
        else:
            row.enabled = enabled
        self._cache = None
