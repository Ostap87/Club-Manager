"""Jinja2 environment, page rendering helpers, navigation, flash messages and toasts."""

from __future__ import annotations

import json
import logging
from dataclasses import dataclass, field
from datetime import UTC, date, datetime
from decimal import Decimal
from pathlib import Path
from typing import Annotated, Any
from urllib.parse import quote
from zoneinfo import ZoneInfo

from fastapi import Depends, Request
from fastapi.responses import HTMLResponse, RedirectResponse, Response
from fastapi.templating import Jinja2Templates
from jinja2 import ChoiceLoader, Environment, FileSystemLoader, select_autoescape
from sqlalchemy.orm import Session

from app.core import (
    branding,
    clock,
    hints,
    options,
    personal,
    saved_filters,
    search,
    settings_nav,
    styles,
    timezones,
    usermenu,
)
from app.core.auth import club_switch
from app.core.auth.deps import DbSession, OptionalAuth, SettingsDep, csrf_token_for
from app.core.auth.page_notices import sign_in_notices
from app.core.auth.service import ResolvedSession
from app.core.changes.service import ChangeRequestService
from app.core.config import Settings
from app.core.contact_ways import WAYS, mail_href, way_links
from app.core.context import Actor
from app.core.filters import FilterBar
from app.core.help.chapters import page_help
from app.core.i18n import Translator, get_translator
from app.core.models import Club, Role
from app.core.modules.registry import (
    TOPBAR_EXTENSION_POINT,
    TOPBAR_PANEL_EXTENSION_POINT,
    ModuleAccess,
    NavItem,
    TopbarItem,
    TopbarPanel,
    actor_role_label,
    registry,
)
from app.core.money import currency_sign
from app.core.numbers import fmt_number
from app.core.phones import compact_phone, messenger_links
from app.core.rbac.admin_rights import admin_levels
from app.core.rbac.permissions import Level
from app.core.rbac.service import PermissionService
from app.core.start_page import home_href
from app.core.tours import page_tours, tour_state
from app.core.ui import hidden_ui, module_hidden
from app.core.version import APP_VERSION

log = logging.getLogger("scm.web")

CORE_TEMPLATES = Path(__file__).resolve().parents[1] / "templates"
STATIC_DIR = Path(__file__).resolve().parents[3] / "static"
FLASH_COOKIE = "scm_flash"
FLASH_LEVELS = frozenset({"success", "info", "warning", "error"})


def static_url(path: str) -> str:
    """URL for a static asset with a version query so browsers refetch it after changes."""
    try:
        st = (STATIC_DIR / path).stat()
    except OSError:
        return f"/static/{path}"
    return f"/static/{path}?v={APP_VERSION}-{st.st_mtime_ns}-{st.st_size:x}"


def whole_percent(value: float | Decimal | None) -> int:
    """A share for the bar classes (``w-[{{ share|percent }}%]``): 0 to 100, and never an
    empty bar for something that is there."""
    share = float(value or 0)
    return 0 if share <= 0 else min(100, max(1, round(share)))


def build_environment() -> Environment:
    dirs = [CORE_TEMPLATES] + [
        m.templates_dir for m in registry.all() if m.templates_dir is not None
    ]
    env = Environment(
        loader=ChoiceLoader([FileSystemLoader(str(d)) for d in dirs]),
        autoescape=select_autoescape(["html", "xml"]),
        trim_blocks=True,
        lstrip_blocks=True,
        cache_size=-1,  # every template there is; the default keeps 400, and there are more
    )
    env.filters["tojson_attr"] = lambda v: json.dumps(v, ensure_ascii=False)
    # ``{{ w.weight_kg|num }}`` -> "76,5"; ``|num(signed=true)`` -> "+1,5".
    env.filters["num"] = fmt_number
    env.filters["percent"] = whole_percent
    env.filters["currency_sign"] = currency_sign  # "UAH" -> "₴"
    env.filters["clipboard_phone"] = compact_phone
    env.filters["messenger_links"] = messenger_links
    env.filters["mailto"] = mail_href
    # The ways of a person as links, and what the question about them offers.
    env.globals["way_links"] = way_links
    env.globals["contact_way_keys"] = WAYS
    env.globals["static"] = static_url
    env.globals["app_version"] = APP_VERSION
    # The phrase after "Affects:" of a settings page (``core/admin/_parts.html``).
    env.globals["affects_key"] = settings_nav.affects_key
    env.globals["settings_current"] = settings_nav.current
    env.globals["settings_head_only"] = settings_nav.head_only_path
    return env


_templates: Jinja2Templates | None = None


def init_templates() -> Jinja2Templates:
    global _templates
    _templates = Jinja2Templates(env=build_environment())
    return _templates


def templates() -> Jinja2Templates:
    if _templates is None:
        return init_templates()
    return _templates


@dataclass
class NavEntry:
    label: str
    href: str
    icon: str
    active: bool
    count: int = 0
    # A group has ``children`` and a ``key``; ``open`` says whether it is expanded.
    key: str = ""
    children: list[NavEntry] = field(default_factory=list)
    open: bool = False
    # Open only because the current page is inside, not because the user opened it.
    forced: bool = False
    # Entries inside groups can be pinned to the top of the menu by the user.
    pinnable: bool = False
    pinned: bool = False
    # The label outside a group, when the one inside is shorter ("List" of athletes).
    full: str = ""
    # The label in the phone's bottom bar, when the menu's one is too long for it.
    short: str = ""
    # False: never in the phone's bottom bar.
    bar: bool = True
    # The place among what the groups hold, for the bottom bar (``NavItem.order_for``).
    order: int = 0
    # A group of ``NAV_TABBED``: its pages, drawn as one row of tabs above each of them
    # (``core/partials/_section_tabs.html``).
    tabs: list[NavEntry] = field(default_factory=list)


# Menu groups: key -> (label key, icon). Modules put their entries into a group with
# ``NavItem.group``; an unknown group is treated as "no group".
NAV_GROUPS: dict[str, tuple[str, str]] = {
    "athletes": ("nav.group.athletes", "users"),
    "training": ("nav.group.training", "calendar"),
    "competitions": ("nav.group.competitions", "trophy"),
    "comms": ("nav.group.comms", "send"),
    "data": ("nav.group.data", "table"),
    "club": ("nav.group.club", "shield"),
    "mine": ("nav.group.mine", "user"),  # the personal cabinet: what the club knows of me
}
# Groups that are one entry of the menu; their pages are its tabs, by ``NavItem.order``.
NAV_TABBED: frozenset[str] = frozenset({"comms"})
# What a role opens most comes first. A coach works with people and competitions and
# then talks to them; an administrator looks at reports before the messengers.
NAV_GROUP_ORDER: dict[Role, tuple[str, ...]] = {
    Role.ADMIN: ("athletes", "training", "competitions", "data", "comms", "club"),
    Role.COACH: ("training", "athletes", "competitions", "comms", "data", "club"),
    Role.ATHLETE: ("mine", "club", "training", "competitions", "athletes", "comms", "data"),
}
NAV_OPEN_COOKIE = "scm_nav_open"  # expanded groups, written by static/js/app.js
NAV_PINS_COOKIE = "scm_nav_pins"  # pinned entries, written by POST /nav/pin
MAX_NAV_PINS = 6


def nav_open_groups(request: Request) -> frozenset[str]:
    raw = request.cookies.get(NAV_OPEN_COOKIE, "")
    return frozenset(k for k in raw.split(".") if k in NAV_GROUPS)


def nav_pins(request: Request) -> tuple[str, ...]:
    """Pinned hrefs in the order they were pinned. Unknown ones are dropped later, when
    they are matched against the entries the user may see."""
    raw = request.cookies.get(NAV_PINS_COOKIE, "")
    out: list[str] = []
    for href in raw.split("|"):
        if href.startswith("/") and len(href) <= 64 and href not in out:
            out.append(href)
    return tuple(out[:MAX_NAV_PINS])


ADMIN_CHANGES = "/admin/changes"


def _pending_changes(db: Session, actor: Actor) -> tuple[int, int]:
    """Pending change requests: (waiting for the actor's decision, the actor's own)."""
    assert actor.club_id is not None
    return ChangeRequestService(db, clock.club_context(db, actor.club_id, actor)).waiting()


def nav_active(path: str, href: str) -> bool:
    """Whole-segment prefix match, so "/me" is not active on "/medical"."""
    if path == href:
        return True
    return href != "/" and path.startswith(href.rstrip("/") + "/")


def visible_nav_items(
    db: Session, actor: Actor, perms: PermissionService, *, only: str | None = None
) -> list[NavItem]:
    """Menu entries of the enabled modules that this user may see, unordered. ``only``:
    the entry of this address and no other."""
    assert actor.club_id is not None
    access = ModuleAccess(db, actor.club_id)
    hidden = hidden_ui(db, actor)
    items = []
    for spec in registry.all():
        if not access.is_enabled(spec.name, actor.role):
            continue
        for item in spec.nav:
            if only is not None and item.href != only:
                continue
            if item.admin_only and not actor.is_admin:
                continue
            if item.superadmin_only and not actor.is_superadmin:
                continue
            if item.roles and (actor.role is None or actor.role.value not in item.roles):
                continue
            if item.club_roles and (
                actor.club_role is None or actor.club_role.value not in item.club_roles
            ):
                continue
            if item.ui_key in hidden:
                continue
            if item.permission and not perms.can(item.permission):
                continue
            if item.useful is not None and not item.useful(db, actor, perms, access):
                continue
            if item.shown is not None and not _has_something(db, actor, item):
                continue
            items.append(item)
    return items


def _has_something(db: Session, actor: Actor, item: NavItem) -> bool:
    assert item.shown is not None and actor.club_id is not None
    try:
        return item.shown(db, clock.club_context(db, actor.club_id, actor))
    except Exception:  # a broken question must not break every page
        log.exception("The menu entry %s could not say whether it is shown", item.href)
        return True


def menu_items(items: list[NavItem]) -> list[NavItem]:
    """The entries the menu shows: a tab of another visible entry is found there."""
    hrefs = {i.href for i in items}
    return [i for i in items if i.tab_of not in hrefs]


def _grouped(items: list[NavItem]) -> tuple[list[NavItem], dict[str, list[NavItem]]]:
    """Split entries into top-level ones and real groups. A group with a single visible
    entry is not a group: the entry goes to the top level."""
    by_group: dict[str, list[NavItem]] = {}
    top: list[NavItem] = []
    for i in items:
        if i.group in NAV_GROUPS:
            by_group.setdefault(i.group, []).append(i)
        else:
            top.append(i)
    return top, by_group


def pinnable_hrefs(items: list[NavItem]) -> set[str]:
    """Entries the user can pin: those shown inside a group, as its rows or its tabs."""
    _top, by_group = _grouped(menu_items(items))
    return {i.href for members in by_group.values() if len(members) > 1 for i in members}


def _changes_entry(db: Session, actor: Actor, t: Translator, path: str) -> NavEntry | None:
    if actor.role == Role.ATHLETE:  # their requests are listed in the cabinet
        return None
    to_decide, mine = _pending_changes(db, actor)
    if actor.is_admin:
        # The administration itself is in the user menu (``app.core.usermenu``); the change
        # requests are not a page of the settings, so they always keep their menu entry,
        # with the counter while some wait for a decision.
        on_page = path.startswith(ADMIN_CHANGES) or nav_active(path, "/changes")
        return NavEntry(t.gettext("nav.changes"), ADMIN_CHANGES, "inbox", on_page, to_decide)
    elif to_decide or mine or path.startswith("/changes"):
        on_page = path.startswith("/changes")
        # A coach with requests to decide sees them named as the administrator does.
        label = "nav.changes" if to_decide else "nav.my_changes"
        return NavEntry(t.gettext(label), "/changes", "inbox", on_page, to_decide + mine)
    return None


LAST = 1000  # after every ``NavItem.order``


def build_nav(
    db: Session,
    actor: Actor,
    perms: PermissionService,
    t: Translator,
    path: str,
    *,
    open_groups: frozenset[str] = frozenset(),
    pins: tuple[str, ...] = (),
) -> list[NavEntry]:
    """The sidebar: top-level entries, change requests (last when none wait), the user's
    pinned entries, then the groups in the order of the user's role. A group with a single
    visible entry is shown as that entry; a group of ``NAV_TABBED`` is one entry that opens
    its first page and holds the others as ``tabs``."""
    role = actor.role or Role.COACH
    # The entries with place == "user" are in the user menu of the top bar instead.
    visible = [i for i in visible_nav_items(db, actor, perms) if i.place != "user"]
    items = sorted(menu_items(visible), key=lambda i: (i.order_for(role.value), i.href))
    # The pages an entry also stands for: its tabs.
    tabs: dict[str, list[str]] = {}
    for i in visible:
        if i.tab_of:
            tabs.setdefault(i.tab_of, []).append(i.href)

    counted: dict[str, int] = {}

    def count(i: NavItem) -> int:
        """The entry's number, asked once (a pinned entry is in the menu twice)."""
        if i.count is None or actor.club_id is None:
            return 0
        if i.href not in counted:
            try:
                ctx = clock.club_context(db, actor.club_id, actor)
                counted[i.href] = int(i.count(db, ctx))
            except Exception:  # a broken counter must not break every page
                log.exception("Menu counter of %s failed", i.href)
                counted[i.href] = 0
        return counted[i.href]

    def entry(i: NavItem, *, child: bool = False) -> NavEntry:
        label_key = i.child_label_key if child and i.child_label_key else i.label_key
        # "/my" is not the current page on "/my/messages" when that has its own entry.
        active = any(nav_active(path, h) for h in (i.href, *tabs.get(i.href, ()))) and not any(
            len(o.href) > len(i.href) and nav_active(path, o.href) for o in items
        )
        full = t.gettext(i.label_key) if label_key != i.label_key else ""
        short = t.gettext(i.bar_label_key) if i.bar_label_key else ""
        href = i.href
        if href == "/" and actor.club_id is not None:  # "/" may open another page
            href = home_href(db, clock.club_context(db, actor.club_id, actor))
        return NavEntry(
            t.gettext(label_key),
            href,
            i.icon,
            active,
            count(i),
            full=full,
            short=short,
            bar=i.bar,
            order=i.order_for(role.value),
        )

    top, grouped = _grouped(items)
    entries = [entry(i) for i in top]
    changes = _changes_entry(db, actor, t, path)
    # With nothing waiting the entry goes last, so it takes no place in the phone's bar.
    quiet = changes is not None and not (changes.count or changes.active)
    if changes is not None and not quiet:
        entries.append(changes)

    in_groups = {i.href: i for members in grouped.values() if len(members) > 1 for i in members}
    pinned = [href for href in pins if href in in_groups]
    for href in pinned:
        e = entry(in_groups[href])
        e.pinnable = e.pinned = True
        entries.append(e)

    order = NAV_GROUP_ORDER.get(role, ())
    # A group missing from the role's order still shows, after the ordered ones.
    for key in (*order, *(k for k in NAV_GROUPS if k not in order)):
        members = grouped.get(key, [])
        if len(members) == 1:
            entries.append(entry(members[0]))
        elif members and key in NAV_TABBED:
            label_key, icon = NAV_GROUPS[key]
            row = [entry(i, child=True) for i in members]
            for c in row:
                c.pinned = c.href in pinned
            entries.append(
                NavEntry(
                    t.gettext(label_key),
                    row[0].href,
                    icon,
                    # On a pinned page the pinned copy is the current one: one per menu.
                    any(c.active and not c.pinned for c in row),
                    sum(c.count for c in row),
                    key=key,
                    order=min(c.order for c in row),
                    tabs=row,
                )
            )
        elif members:
            label_key, icon = NAV_GROUPS[key]
            children = [entry(i, child=True) for i in members]
            for c in children:
                c.pinnable = True
                c.pinned = c.href in pinned
                # The pinned copy at the top is the "current page" link: one per menu.
                c.active = c.active and not c.pinned
            active = any(c.active for c in children)
            entries.append(
                NavEntry(
                    t.gettext(label_key),
                    "",
                    icon,
                    active,
                    sum(c.count for c in children),
                    key=key,
                    children=children,
                    open=active or key in open_groups,
                    forced=active and key not in open_groups,
                )
            )
    if quiet and changes is not None:
        changes.order = LAST
        entries.append(changes)
    return entries


BOTTOM_NAV_SLOTS = 4
REMEMBER_FOR = 365 * 24 * 3600  # seconds, see ``Page.remember``


def bottom_nav(nav: list[NavEntry]) -> list[NavEntry]:
    """The bar at the bottom of a phone screen: the first entries of the menu in the
    menu's own order (top-level ones, the user's pins, then what the groups hold). So it
    follows the role, and pinning an entry brings it into the bar. The groups share the
    places by the order of their entries: the first group does not take them all, so an
    administrator has both the athletes and the schedule at hand."""
    first = next((n for n, item in enumerate(nav) if item.children), len(nav))
    held = [e for item in nav[first:] for e in item.children or [item]]
    out: list[NavEntry] = []
    seen: set[str] = set()
    for e in [*nav[:first], *sorted(held, key=lambda e: (e.order, e.href))]:
        if e.href in seen or not e.bar:
            continue
        seen.add(e.href)
        out.append(e)
        if len(out) == BOTTOM_NAV_SLOTS:
            break
    return out


def section_tabs(nav: list[NavEntry]) -> NavEntry | None:
    """The entry whose tabs are drawn above the current page: the one that holds it."""
    return next((e for e in nav if any(c.active for c in e.tabs)), None)


def build_topbar(db: Session, actor: Actor, t: Translator, path: str) -> list[NavEntry]:
    assert actor.club_id is not None
    access = ModuleAccess(db, actor.club_id)
    ctx = clock.club_context(db, actor.club_id, actor)
    items: list[TopbarItem] = [
        item
        for name, item in registry.extensions(TOPBAR_EXTENSION_POINT)
        if isinstance(item, TopbarItem)
        and access.is_enabled(name, actor.role)
        and not module_hidden(db, actor, name)
        and (not item.roles or (actor.role is not None and actor.role.value in item.roles))
    ]
    entries = []
    for i in sorted(items, key=lambda i: i.order):
        try:
            count = i.count(db, ctx) if i.count else 0
        except Exception:  # a broken counter must not break every page
            log.exception("Top bar counter %s failed", i.key)
            count = 0
        entries.append(NavEntry(t.gettext(i.label_key), i.href, i.icon, path == i.href, count))
    return entries


def build_topbar_panels(db: Session, actor: Actor) -> list[dict[str, Any]]:
    """The modules' panels beside the club's mark: ``{"template", "panel"}`` of each."""
    assert actor.club_id is not None
    access = ModuleAccess(db, actor.club_id)
    ctx = clock.club_context(db, actor.club_id, actor)
    items: list[TopbarPanel] = [
        item
        for name, item in registry.extensions(TOPBAR_PANEL_EXTENSION_POINT)
        if isinstance(item, TopbarPanel)
        and (not item.roles or (actor.role is not None and actor.role.value in item.roles))
        and access.is_enabled(name, actor.role)
    ]
    panels = []
    for i in sorted(items, key=lambda i: i.order):
        try:
            data = i.context(db, ctx)
        except Exception:  # a broken panel must not break every page
            log.exception("Top bar panel %s failed", i.key)
            continue
        if data is not None:
            panels.append({"template": i.template, "panel": data})
    return panels


class Page:
    """Per-request rendering helper (inject with ``PageDep``)."""

    def __init__(
        self, request: Request, db: Session, settings: Settings, auth: ResolvedSession | None
    ) -> None:
        self.request = request
        self.db = db
        self.settings = settings
        self.auth = auth
        self.t = get_translator(settings.default_locale)
        self._admin_levels: dict[str, Level] | None = None
        self.remembered: dict[str, str] = {}  # cookies to set with the page: ``remember``

    def admin_can(self, key: str, level: str = "read") -> bool:
        """Whether the signed-in administrator holds the admin right ``key`` at ``level``
        (``app.core.rbac.admin_rights``); False for anybody else. Templates call it as
        ``admin_can("admin.trash", "write")``."""
        actor: Actor | None = getattr(self.request.state, "actor", None)
        if self.auth is None or actor is None or not (actor.is_admin or actor.is_superadmin):
            return False
        if self._admin_levels is None:
            self._admin_levels = admin_levels(self.db, actor)
        return self._admin_levels[key].rank >= Level(level).rank

    def can_open_audit(self) -> bool:
        """The change log («Журнал змін») opens for the super-administrator alone
        (settings specification 4.5); the short histories link to it only for him."""
        actor: Actor | None = getattr(self.request.state, "actor", None)
        return self.auth is not None and actor is not None and actor.is_superadmin

    def may_restore(self) -> bool:
        """A deleted record's "restore" button on a module's page: an administrator needs
        ``admin.trash`` "write" for it, like the trash; others are left to the page."""
        actor: Actor | None = getattr(self.request.state, "actor", None)
        if actor is None or not actor.is_admin:
            return True
        return self.admin_can("admin.trash", "write")

    def settings_href(self, key: str) -> str:
        """The address of the settings page ``key`` (``AdminTab.key``) when this user may
        open it, by the same check as the settings' own menu; "" otherwise. Templates
        link to a settings page with it: ``settings_href("club_mail")``."""
        actor: Actor | None = getattr(self.request.state, "actor", None)
        if self.auth is None or actor is None or not actor.is_admin or actor.club_id is None:
            return ""
        tab = settings_nav.find(settings_nav.build(self.db, actor), key)
        return tab.href if tab is not None else ""

    def in_menu(self, href: str) -> bool:
        """Whether the user's menu holds the entry ``href`` (its module is on, the entry
        is not hidden and the user has its permission): a page links to another section
        only then, e.g. ``in_menu("/mail")``."""
        actor: Actor | None = getattr(self.request.state, "actor", None)
        if self.auth is None or actor is None or actor.club_id is None:
            return False
        perms = PermissionService(self.db, actor)
        return bool(visible_nav_items(self.db, actor, perms, only=href))

    @property
    def is_htmx(self) -> bool:
        return self.request.headers.get("HX-Request") == "true"

    def zone(self) -> ZoneInfo:
        """The time zone of the signed-in user's club; the installation's when nobody is
        signed in (the sign-in page, the setup wizard)."""
        club_id = self._club_id
        if club_id is None:
            return timezones.installation_zone()
        return clock.club_timezone(self.db, club_id)

    def fmt_dt(self, value: datetime | None) -> str:
        """A stored moment (UTC) as the club's wall clock reads it: dd.mm.yyyy HH:MM in
        the club's time zone."""
        if value is None:
            return ""
        if value.tzinfo is None:
            value = value.replace(tzinfo=UTC)
        return value.astimezone(self.zone()).strftime("%d.%m.%Y %H:%M")

    def role_label(self, actor: Actor | None) -> str:
        """How the signed-in person's role is named (``actor_role_label``), translated."""
        if actor is None:
            return ""
        key = actor_role_label(self.db, actor)
        return self.t.gettext(key) if key else ""

    def fmt_iso(self, value: object) -> str:
        """A moment kept as ISO text (a status record, the manifest of a package) the way
        ``fmt_dt`` shows one; text that is not a moment is shown as it is."""
        if not value:
            return ""
        try:
            return self.fmt_dt(datetime.fromisoformat(str(value)))
        except ValueError:
            return str(value)

    def fmt_date(self, value: date | None) -> str:
        """dd.mm.yyyy. Of a stored moment (a UTC datetime): the day it was in the club."""
        if value is None:
            return ""
        if isinstance(value, datetime):
            if value.tzinfo is None:
                value = value.replace(tzinfo=UTC)
            value = value.astimezone(self.zone())
        return value.strftime("%d.%m.%Y")

    @property
    def _club_id(self) -> str | None:
        return self.auth.session.club_id if self.auth is not None else None

    def option(self, key: str) -> Any:
        """The value of a club option (``app.core.options``) for the club of the
        signed-in user; the declared default when nobody is signed in. Templates call
        it as ``option("membership.freeze")``."""
        club_id = self._club_id
        if club_id is None:
            return options.find(key).option.default_value()
        return options.ClubOptions(self.db, club_id).get(key)

    def local_now(self) -> datetime:
        """The club's wall clock (the installation's when nobody is signed in): an aware
        datetime in the club's zone, for display and for taking the date or the time of
        day. Never store it, bind it into a query or compare it with a column: a stored
        moment is ``app.core.db.utcnow()``."""
        return clock.local_now_in(self.zone())

    def today(self) -> date:
        """Which day it is in the club: what a route hands to its template as "today"
        instead of ``date.today()``; a template may call ``page.today()`` itself."""
        return self.local_now().date()

    def _flash(self) -> dict[str, str] | None:
        raw = self.request.cookies.get(FLASH_COOKIE)
        if not raw or ":" not in raw:
            return None
        level, key = raw.split(":", 1)
        if level not in FLASH_LEVELS or not self.t.has(key):
            return None
        return {"level": level, "message": self.t.gettext(key)}

    def context(self, **extra: Any) -> dict[str, Any]:
        actor: Actor | None = getattr(self.request.state, "actor", None)
        ctx: dict[str, Any] = {
            "request": self.request,
            "_": self.t.gettext,
            "ngettext": self.t.ngettext,
            "lang": self.t.lang,
            "settings": self.settings,
            "csrf_token": csrf_token_for(self.request, self.auth, self.settings),
            "flash": self._flash(),
            "path": self.request.url.path,
            # Where "pin" and similar small forms return to: the page with its filters.
            "path_qs": self.request.url.path
            + (f"?{self.request.url.query}" if self.request.url.query else ""),
            "is_htmx": self.is_htmx,
            "actor": actor,
            "user": self.auth.user if self.auth else None,
            "nav": [],
            "bottom_nav": [],
            "section_tabs": None,
            "topbar": [],
            "topbar_panels": [],
            "club": None,
            "Role": Role,
            "has_t": self.t.has,
            "fmt_dt": self.fmt_dt,
            "fmt_date": self.fmt_date,
            "role_label": self.role_label,
            "option": self.option,
            # The administrator's rights: ``admin_can("admin.users", "write")``.
            "admin_can": self.admin_can,
            # Whether the change log opens for this user (the super-administrator alone).
            "can_open_audit": self.can_open_audit,
            "may_restore": self.may_restore,
            # Links to other places only for whoever may open them.
            "settings_href": self.settings_href,
            "in_menu": self.in_menu,
            # The helper itself: ``page.today()``, ``page.local_now()``.
            "page": self,
            # About the sign-in itself (``app.core.auth.page_notices``).
            "sign_in_notices": lambda: sign_in_notices(self),
            "ui_hidden": frozenset(),
            "enabled_modules": frozenset(),
            "tours": [],
            "tour_auto": "",
            "tours_off": False,
            "show_help": False,
            # A cabinet has no tours: a plain link to the chapter about the page.
            "cabinet_help": False,
            "manual_href": "/help",
            # The shell (stage 2): the club's mark, the search, hints, the theme and the
            # user menu, each answered by its own module of app.core.
            "brand": None,
            "search_scopes": [],
            "hints_on": True,
            "theme_pref": "",
            "user_menu": [],
            "user_photo": None,
            # The super-administrator's club menu (``app.core.auth.club_switch``).
            "club_switch": [],
        }
        if self.auth is not None and actor is not None:
            perms = PermissionService(self.db, actor)
            ctx["perms"] = perms
            ctx["ui_hidden"] = hidden_ui(self.db, actor)
            if actor.club_id is not None:
                access = ModuleAccess(self.db, actor.club_id)
                ctx["enabled_modules"] = frozenset(
                    m.name for m in registry.all() if access.is_enabled(m.name, actor.role)
                )
            ctx["club"] = self.db.get(Club, self.auth.session.club_id)
            ctx["nav"] = build_nav(
                self.db,
                actor,
                perms,
                self.t,
                self.request.url.path,
                open_groups=nav_open_groups(self.request),
                pins=nav_pins(self.request),
            )
            ctx["bottom_nav"] = bottom_nav(ctx["nav"])
            ctx["section_tabs"] = section_tabs(ctx["nav"])
            if not self.is_htmx:
                try:
                    ctx["manual_href"] = page_help(
                        self.db, actor, perms, self.request.url.path, self.t.lang
                    )
                except Exception:  # the manual must never take a page away
                    log.exception("The help link of %s failed", self.request.url.path)
            # Hints belong to whole pages of somebody who can already use the application
            # (not to HTMX fragments, not while the password must be changed).
            # The hints are written for the staff; a personal cabinet has a link instead.
            whole = not self.auth.user.must_change_password and not self.is_htmx
            ctx["cabinet_help"] = whole and actor.role == Role.ATHLETE
            if actor.club_id is not None and whole and actor.role != Role.ATHLETE:
                ctx["show_help"] = True
                found = page_tours(self.db, actor, perms, self.request.url.path)
                state = tour_state(self.db, actor)
                ctx["tours"] = found
                ctx["tours_off"] = state.off
                if self.settings.tours_auto and not state.off:
                    ctx["tour_auto"] = next((t.key for t in found if t.key not in state.seen), "")
            ctx["brand"] = branding.brand_for(self.db, ctx["club"])
            ctx["hints_on"] = hints.enabled(self.db, actor)
            ctx["theme_pref"] = personal.theme(self.db, actor)
            ctx["user_photo"] = usermenu.photo(self.db, actor)
            # While a temporary password must be changed, the top bar has nothing but the
            # user menu with the theme and signing out.
            if not self.auth.user.must_change_password:
                path = self.request.url.path
                ctx["topbar"] = build_topbar(self.db, actor, self.t, path)
                # hx-target="body" replaces the page with its top bar; htmx names no target
                # then (HX-Target is the id of an element, and the body has none).
                if not self.is_htmx or "HX-Target" not in self.request.headers:
                    ctx["topbar_panels"] = build_topbar_panels(self.db, actor)
                ctx["search_scopes"] = search.scopes_for(self.db, actor, perms)
                ctx["user_menu"] = usermenu.build(self.db, actor, perms, self.t, path)
                ctx["club_switch"] = club_switch.choices(self.db, actor)
            if actor.is_admin and self.request.url.path.startswith("/admin"):
                ctx["admin_tabs"] = settings_nav.build(self.db, actor)
                ctx["admin_tab_groups"] = settings_nav.group(
                    ctx["admin_tabs"], settings_nav.waiting(self.db, actor, ctx["admin_tabs"])
                )
        else:
            # Nobody is signed in (the sign-in page): the installation's only club, if any.
            ctx["brand"] = branding.brand_for(self.db, None)
        ctx["ui_style"] = styles.for_request(
            self.db, actor if self.auth is not None else None, self._club_id, ctx["path"]
        )
        ctx["theme_colors"] = styles.theme_colors(ctx["ui_style"])
        ctx.update(extra)
        bar = ctx.get("bar")
        if isinstance(bar, FilterBar) and self.auth is not None and actor is not None:
            bar.saved = saved_filters.sets(self.db, actor, bar.key)
        return ctx

    def render(
        self,
        name: str,
        status_code: int = 200,
        headers: dict[str, str] | None = None,
        **extra: Any,
    ) -> HTMLResponse:
        response = templates().TemplateResponse(
            self.request, name, self.context(**extra), status_code=status_code, headers=headers
        )
        if self.request.cookies.get(FLASH_COOKIE):
            response.delete_cookie(FLASH_COOKIE)
        for key, value in self.remembered.items():
            response.set_cookie(
                key,
                value,
                max_age=REMEMBER_FOR,
                path="/",
                samesite="lax",
                secure=self.settings.secure_cookies,
            )
        return response

    def remember(self, cookie: str, value: str) -> None:
        """Keep a choice of this browser (no secret: scripts may read it) with the page
        that is about to be rendered."""
        if self.request.cookies.get(cookie) != value:
            self.remembered[cookie] = value

    def toast(self, response: Response, key: str, level: str = "success", **kw: Any) -> Response:
        # Header values must be latin-1: keep the JSON ASCII (htmx decodes the escapes).
        response.headers["HX-Trigger"] = json.dumps(
            {"toast": {"level": level, "message": self.t.gettext(key, **kw)}}, ensure_ascii=True
        )
        return response


def get_page(request: Request, db: DbSession, settings: SettingsDep, auth: OptionalAuth) -> Page:
    return Page(request, db, settings, auth)


PageDep = Annotated[Page, Depends(get_page)]


def redirect(url: str, *, flash: tuple[str, str] | None = None, htmx: bool = False) -> Response:
    """Redirect after POST. ``flash`` = (level, i18n key)."""
    if htmx:
        # Encoded as ``RedirectResponse`` encodes its ``Location``: a header holds no
        # control character and nothing outside ASCII.
        target = quote(url, safe=":/%#?=@[]!$&'()*+,;")
        response: Response = Response(status_code=204, headers={"HX-Redirect": target})
    else:
        response = RedirectResponse(url, status_code=303)
    if flash:
        response.set_cookie(
            FLASH_COOKIE, f"{flash[0]}:{flash[1]}", max_age=30, httponly=True, samesite="lax"
        )
    return response


def login_redirect(next_path: str) -> RedirectResponse:
    return RedirectResponse(f"/login?next={quote(next_path)}", status_code=303)
