"""Guided tours: short step-by-step hints on a page ("this is the menu", "here you add an
athlete"). A module declares its tours in ``ModuleSpec.tours``; core adds its own. A tour
starts by itself the first time a user opens its page and can be started again from the
help button; every user can switch the automatic start off.

What a user has seen is a per-user preference (``tours``): ``{"seen": [...], "off": bool}``.
"""

from __future__ import annotations

from dataclasses import dataclass, field

from sqlalchemy.orm import Session

from app.core.context import Actor
from app.core.modules.registry import ModuleAccess, Tour, TourStep, registry
from app.core.prefs import get_pref, set_pref
from app.core.rbac.service import PermissionService
from app.core.ui import blocked_path, module_hidden

PREF = "tours"
MAX_SEEN = 200

# Tours of pages that belong to core.
CORE_TOURS: tuple[Tour, ...] = (
    Tour(
        key="admin.users",
        path="/admin/users",
        title_key="tour.admin_users.title",
        admin_only=True,
        steps=(
            TourStep(
                "tour.admin_users.invite.title",
                "tour.admin_users.invite.text",
                "users-invite",
            ),
            TourStep("tour.admin_users.list.title", "tour.admin_users.list.text", "users-list"),
            TourStep(
                "tour.admin_users.rights.title",
                "tour.admin_users.rights.text",
                "admin-tabs",
            ),
        ),
    ),
)


@dataclass
class TourState:
    seen: list[str] = field(default_factory=list)
    off: bool = False


def all_tours() -> list[Tour]:
    return [*CORE_TOURS, *(t for spec in registry.all() for t in spec.tours)]


def page_tours(db: Session, actor: Actor, perms: PermissionService, path: str) -> list[Tour]:
    """Tours of this page that the user may take, in their order."""
    if actor.club_id is None or blocked_path(db, actor, path):
        return []
    found = [t for t in CORE_TOURS if t.path == path]
    access = ModuleAccess(db, actor.club_id)
    for spec in registry.all():
        mine = [t for t in spec.tours if t.path == path]
        if not mine or not access.is_enabled(spec.name, actor.role):
            continue
        if module_hidden(db, actor, spec.name):
            continue
        found += mine
    role = actor.role.value if actor.role is not None else ""
    return sorted(
        (
            t
            for t in found
            if (not t.roles or role in t.roles)
            and (not t.admin_only or actor.is_admin)
            and (t.permission is None or perms.can(t.permission))
        ),
        key=lambda t: t.order,
    )


def tour_state(db: Session, actor: Actor) -> TourState:
    if not actor.user_id or actor.club_id is None:
        return TourState()
    raw = get_pref(db, actor.user_id, actor.club_id, PREF, {})
    if not isinstance(raw, dict):
        return TourState()
    seen = [str(k) for k in raw.get("seen", []) if isinstance(k, str)]
    return TourState(seen=seen, off=bool(raw.get("off")))


def _save(db: Session, actor: Actor, state: TourState, *, mark: bool = False) -> None:
    """``mark``: a tour was shown, which is no choice of the person (``set_pref``)."""
    if not actor.user_id or actor.club_id is None:
        return
    value = {"seen": state.seen[-MAX_SEEN:], "off": state.off}
    kept = value if state.seen or state.off else None
    set_pref(db, actor.user_id, actor.club_id, PREF, kept, mark=mark)


def mark_seen(db: Session, actor: Actor, key: str) -> bool:
    """Remember that the user was shown a tour. False: there is no such tour."""
    if key not in {t.key for t in all_tours()}:
        return False
    state = tour_state(db, actor)
    if key not in state.seen:
        state.seen.append(key)
        _save(db, actor, state, mark=True)
    return True


def set_auto(db: Session, actor: Actor, on: bool) -> None:
    state = tour_state(db, actor)
    state.off = not on
    _save(db, actor, state)


def reset(db: Session, actor: Actor) -> None:
    """Show every tour again, as to a new user."""
    _save(db, actor, TourState())
