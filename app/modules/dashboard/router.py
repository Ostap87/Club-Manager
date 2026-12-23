from __future__ import annotations

from dataclasses import dataclass, replace
from typing import Any

from fastapi import APIRouter, Request
from fastapi.responses import Response
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from app.core.auth.deps import ClubCtx, DbSession, Perms, SettingsDep
from app.core.context import ClubContext
from app.core.i18n import Translator, get_translator
from app.core.models import Club, Role
from app.core.modules.registry import (
    HOME_PAGE_EXTENSION_POINT,
    DashboardWidget,
    FactItem,
    HomeAction,
    HomePage,
    ModuleAccess,
    registry,
)
from app.core.prefs import get_pref, set_pref
from app.core.rbac.admin_rights import has_admin_right
from app.core.rbac.permissions import Decision
from app.core.rbac.service import PermissionDenied, PermissionService
from app.core.ui import blocked_path, hidden_ui
from app.core.web.templating import PageDep, redirect
from app.modules.dashboard.widgets import ONBOARDING_DISMISSED, _club_rows

web = APIRouter(include_in_schema=False)
api = APIRouter(tags=["dashboard"])


@dataclass
class RenderedWidget:
    key: str
    template: str
    width: int
    context: dict[str, Any]


@web.post("/dashboard/first-steps/dismiss")
def dismiss_first_steps(db: DbSession, ctx: ClubCtx) -> Response:
    if not ctx.actor.is_admin:
        raise PermissionDenied("admin")
    club = db.get(Club, ctx.club_id)
    if club is not None:
        club.settings = {**(club.settings or {}), ONBOARDING_DISMISSED: True}
        db.commit()
    return redirect("/")


PREF_KEY = "dashboard.widgets"
FACT_NAMES = 3  # how many people a fact names before "and N more"
MAX_TILES = 8
FIRST_STEPS = "first_steps"


@dataclass
class Tile:
    label_key: str
    href: str
    icon: str
    caption_key: str | None
    count: int


@dataclass
class RenderedFact:
    key: str
    label_key: str
    href: str | None
    icon: str
    tone: str
    count: int
    items: list[FactItem]  # the first few; a link the viewer cannot open is None
    more: int


def _visible_modules(db: Session, ctx: ClubContext) -> list[Any]:
    """Modules that are on for the user and not hidden from them by the administrator."""
    access = ModuleAccess(db, ctx.club_id)
    hidden = hidden_ui(db, ctx.actor)
    out = []
    for spec in registry.all():
        if not access.is_enabled(spec.name, ctx.actor.role):
            continue
        if spec.nav and spec.nav[0].hideable and spec.nav[0].ui_key in hidden:
            continue  # a hidden section takes its shortcuts and facts with it
        out.append(spec)
    return out


def home_actions(db: Session, ctx: ClubContext, perms: PermissionService) -> list[HomeAction]:
    actions = [
        a
        for spec in _visible_modules(db, ctx)
        for a in spec.home_actions
        if a.permission is None or perms.decision(a.permission) != Decision.DENY
    ]
    return sorted(actions, key=lambda a: a.order)


def home_tiles(db: Session, ctx: ClubContext, actions: list[HomeAction]) -> list[Tile]:
    """The tiles of the home page: one per target (the first registration wins), at most
    eight, with their numbers counted."""
    seen: set[str] = set()
    out: list[Tile] = []
    for a in actions:
        if a.href in seen:
            continue
        seen.add(a.href)
        count = a.count(db, ctx) if a.count is not None else 0
        out.append(Tile(a.label_key, a.href, a.icon, a.caption_key, max(0, count)))
        if len(out) == MAX_TILES:
            break
    return out


def home_facts(
    db: Session,
    ctx: ClubContext,
    perms: PermissionService,
    shown_widgets: frozenset[str] = frozenset(),
) -> list[RenderedFact]:
    """What matters today, only facts that are not zero and whose block is not on the
    page already. A link into a section the administrator hid from the user becomes
    plain text."""
    hidden = hidden_ui(db, ctx.actor)

    def reachable(link: str | None) -> str | None:
        return None if link is None or blocked_path(db, ctx.actor, link) else link

    out: list[tuple[int, RenderedFact]] = []
    for spec in _visible_modules(db, ctx):
        for f in spec.home_facts:
            if f.permission and not perms.can(f.permission):
                continue
            if f.widget and f"widget:{f.widget}" in hidden:
                continue  # the administrator hid what the fact sums up
            if f.widget and f.widget in shown_widgets:
                continue  # the block on the same page says it already
            items = [
                i if isinstance(i, FactItem) else FactItem(*i)
                for i in (f.items(db, ctx) if f.items is not None else [])
            ]
            count = sum(not i.off for i in items)
            if f.items is None and f.count:
                count = f.count(db, ctx)
            if count <= 0 and not items:
                continue
            fact = RenderedFact(
                f.key,
                f.label_key,
                reachable(f.href),
                f.icon,
                f.tone,
                count,
                [replace(i, href=reachable(i.href)) for i in items[:FACT_NAMES]],
                max(0, len(items) - FACT_NAMES),
            )
            out.append((f.order, fact))
    return [fact for _order, fact in sorted(out, key=lambda x: x[0])]


def permitted_widgets(
    db: Session, ctx: ClubContext, perms: PermissionService
) -> list[DashboardWidget]:
    """Widgets of the enabled modules this user is allowed to have, in display order."""
    access = ModuleAccess(db, ctx.club_id)
    hidden = hidden_ui(db, ctx.actor)
    out: list[DashboardWidget] = []
    for spec in registry.all():
        if not access.is_enabled(spec.name, ctx.actor.role):
            continue
        # A hidden section (its first menu entry) takes its widgets with it.
        if spec.nav and spec.nav[0].hideable and spec.nav[0].ui_key in hidden:
            continue
        for w in spec.widgets:
            if (w.admin_only or w.admin_right) and not ctx.actor.is_admin:
                continue
            if w.superadmin_only and not ctx.actor.is_superadmin:
                continue
            if w.admin_right and not has_admin_right(db, ctx.actor, w.admin_right):
                continue
            if w.permission and not perms.can(w.permission):
                continue
            if w.ui_key in hidden:  # hidden by the administrator (Interface)
                continue
            out.append(w)
    return sorted(out, key=lambda w: w.order)


def _choices(db: Session, ctx: ClubContext) -> dict[str, bool]:
    """The user's own switches: widget key -> on / off. Missing: the widget's default."""
    if ctx.actor.user_id is None:
        return {}
    raw = get_pref(db, ctx.actor.user_id, ctx.club_id, PREF_KEY, {})
    return {str(k): bool(v) for k, v in raw.items()} if isinstance(raw, dict) else {}


def is_on(widget: DashboardWidget, choices: dict[str, bool]) -> bool:
    if widget.choice_label_key is None:  # not a matter of choice (first steps, warnings)
        return True
    return choices.get(widget.key, widget.default_on)


def save_choices(
    db: Session, ctx: ClubContext, perms: PermissionService, enabled: set[str]
) -> None:
    """Remember which of the user's selectable widgets are on. Only differences from the
    defaults are stored, so a widget added later follows its own default."""
    if ctx.actor.user_id is None:
        return
    diff = {
        w.key: (w.key in enabled)
        for w in permitted_widgets(db, ctx, perms)
        if w.choice_label_key is not None and (w.key in enabled) != w.default_on
    }
    # Choices about widgets the user cannot have right now are kept as they were.
    current = {w.key for w in permitted_widgets(db, ctx, perms)}
    kept = {k: v for k, v in _choices(db, ctx).items() if k not in current}
    set_pref(db, ctx.actor.user_id, ctx.club_id, PREF_KEY, {**kept, **diff} or None)


def role_home(db: Session, ctx: ClubContext) -> str | None:
    """Another home page for the user's role, when an enabled module offers one."""
    role = ctx.actor.role.value if ctx.actor.role is not None else ""
    access = ModuleAccess(db, ctx.club_id)
    for name, item in registry.extensions(HOME_PAGE_EXTENSION_POINT):
        if (
            isinstance(item, HomePage)
            and role in item.roles
            and access.is_enabled(name, ctx.actor.role)
        ):
            return item.href
    return None


@web.get("/")
def dashboard(page: PageDep, db: DbSession, ctx: ClubCtx, perms: Perms) -> Response:
    home = role_home(db, ctx)
    if home is not None:
        return redirect(home)
    if ctx.actor.role == Role.ATHLETE:  # the dashboard is the staff's page
        raise PermissionDenied("staff")
    choices = _choices(db, ctx)
    widgets: list[RenderedWidget] = []
    first_steps: RenderedWidget | None = None
    selectable = 0
    chosen = 0  # blocks the user switched on, or any block that shows a warning
    allowed = permitted_widgets(db, ctx, perms)
    for w in allowed:
        selectable += w.choice_label_key is not None
        if not is_on(w, choices):
            continue  # switched off: its queries do not run either
        context = w.context(db, ctx)
        if not context:  # a widget may opt out for this user by returning {}
            continue
        rendered = RenderedWidget(w.key, w.template, w.width, context)
        if w.key == FIRST_STEPS:
            first_steps = rendered  # a full-width card above the tiles
        else:
            widgets.append(rendered)
            chosen += w.choice_label_key is not None or bool(context.get("warning"))
    actions = home_actions(db, ctx, perms)
    shown = frozenset(w.key for w in widgets)
    facts = home_facts(db, ctx, perms, shown)
    no_athletes = any(spec.name == "athletes" for spec in _visible_modules(db, ctx)) and (
        _club_rows(db, "athlete", ctx.club_id) == 0
    )
    # Blocks that need no access right (the user's own notifications) open no section.
    no_access = not actions and not facts and first_steps is None
    no_access = no_access and not any(w.permission or w.admin_only for w in allowed)
    return page.render(
        "dashboard/index.html",
        widgets=widgets,
        first_steps=first_steps,
        can_customize=selectable > 0,
        today=page.today(),
        tiles=home_tiles(db, ctx, actions),
        facts=facts,
        no_athletes=no_athletes and not no_access,
        no_access=no_access,
        quiet=not no_access and not no_athletes and not facts and chosen == 0,
    )


@web.get("/dashboard/customize")
def customize_page(page: PageDep, db: DbSession, ctx: ClubCtx, perms: Perms) -> Response:
    choices = _choices(db, ctx)
    rows = [
        {"key": w.key, "label_key": w.choice_label_key, "on": is_on(w, choices)}
        for w in permitted_widgets(db, ctx, perms)
        if w.choice_label_key is not None
    ]
    return page.render("dashboard/customize.html", rows=rows)


@web.post("/dashboard/customize")
async def customize_save(request: Request, db: DbSession, ctx: ClubCtx, perms: Perms) -> Response:
    form = await request.form()
    if form.get("reset"):
        if ctx.actor.user_id is not None:
            set_pref(db, ctx.actor.user_id, ctx.club_id, PREF_KEY, None)
    else:
        save_choices(db, ctx, perms, {str(v) for v in form.getlist("widgets")})
    db.commit()
    return redirect("/", flash=("success", "common.saved"))


class WidgetOut(BaseModel):
    key: str
    label: str
    enabled: bool
    default: bool


class WidgetsIn(BaseModel):
    enabled: list[str] = Field(max_length=200)


def _widgets_out(
    db: Session, ctx: ClubContext, perms: PermissionService, t: Translator
) -> list[WidgetOut]:
    choices = _choices(db, ctx)
    return [
        WidgetOut(
            key=w.key,
            label=t.gettext(w.choice_label_key),
            enabled=is_on(w, choices),
            default=w.default_on,
        )
        for w in permitted_widgets(db, ctx, perms)
        if w.choice_label_key is not None
    ]


@api.get("/dashboard/widgets", response_model=list[WidgetOut])
def api_widgets(
    db: DbSession, ctx: ClubCtx, perms: Perms, settings: SettingsDep
) -> list[WidgetOut]:
    """The dashboard widgets this user can switch on or off."""
    return _widgets_out(db, ctx, perms, get_translator(settings.default_locale))


@api.put("/dashboard/widgets", response_model=list[WidgetOut])
def api_widgets_save(
    body: WidgetsIn, db: DbSession, ctx: ClubCtx, perms: Perms, settings: SettingsDep
) -> list[WidgetOut]:
    """Switch on exactly the listed widgets (unknown keys are ignored)."""
    save_choices(db, ctx, perms, set(body.enabled))
    db.commit()
    return _widgets_out(db, ctx, perms, get_translator(settings.default_locale))
