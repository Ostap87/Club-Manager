"""Interface visibility: parts of the interface the administrator hides from other users.

Elements come from the installed modules (``ModuleSpec.all_ui_elements``): navigation
entries, dashboard widgets and module parts such as filters or list tabs. The club
default (``user_id='*'``) applies to every non-admin user; a per-user row overrides it.
Administrators always see everything.

Hidden elements are enforced on the server: an element with ``paths`` answers 404 on
those web and API prefixes (``ui_guard``), and modules drop hidden filters, tabs and
options from queries themselves (``hidden_ui``).
"""

from __future__ import annotations

import re
from collections.abc import Iterable
from dataclasses import dataclass

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.context import Actor
from app.core.models import Role, UiSetting
from app.core.modules.registry import ModuleAccess, UiElement, registry

DEFAULT = "*"
_CACHE_KEY = "scm.hidden_ui"
_ELEMENTS_KEY = "scm.ui_elements"


@dataclass(frozen=True)
class UiSection:
    module: str
    label_key: str
    elements: list[UiElement]
    # The function is off for the club or for the coaches: nothing to tidy here.
    off: bool = False


def ui_sections(session: Session | None = None, club_id: str | None = None) -> list[UiSection]:
    """Hideable elements grouped by module. With a club: every installed module with such
    elements, those off for the club or for the coaches marked ``off``."""
    access = ModuleAccess(session, club_id) if session is not None and club_id else None
    out = []
    for spec in registry.all():
        elements = spec.all_ui_elements()
        if elements:
            off = access is not None and not access.is_enabled(spec.name, Role.COACH)
            out.append(UiSection(spec.name, spec.label_key, elements, off))
    return out


def element_module(key: str) -> str | None:
    """The module a hideable element belongs to."""
    return next(
        (spec.name for spec in registry.all() for e in spec.all_ui_elements() if e.key == key),
        None,
    )


def all_hidden_by_default(
    session: Session, club_id: str, module: str, hidden: frozenset[str] | None = None
) -> bool:
    """Every menu entry of the module is hidden for all coaches (the club default): for
    the coaches it works as switched off. ``hidden``: ``hidden_for(session, club_id,
    None)`` when the caller already has it."""
    spec = registry.get(module)
    keys = spec.section_keys() if spec is not None else ()
    if not keys:
        return False
    if hidden is None:
        hidden = hidden_for(session, club_id, None)
    return all(k in hidden for k in keys)


def _elements() -> dict[str, UiElement]:
    return {e.key: e for spec in registry.all() for e in spec.all_ui_elements()}


def hidden_for(session: Session, club_id: str, user_id: str | None) -> frozenset[str]:
    """Element keys hidden for a non-admin user (club default, then the user's overrides)."""
    users = [DEFAULT] if not user_id else [DEFAULT, user_id]
    rows = session.scalars(
        select(UiSetting).where(UiSetting.club_id == club_id, UiSetting.user_id.in_(users))
    ).all()
    state: dict[str, bool] = {}
    for r in sorted(rows, key=lambda r: r.user_id != DEFAULT):  # defaults first
        state[r.element] = r.visible
    hidden = {k for k, v in state.items() if not v}
    elements = _elements()
    for key, el in elements.items():  # a hidden parent hides its children
        parent = el.parent
        while parent is not None and key not in hidden:
            if parent in hidden:
                hidden.add(key)
            parent = elements[parent].parent if parent in elements else None
    return frozenset(hidden)


def hidden_ui(session: Session, actor: Actor) -> frozenset[str]:
    """Hidden element keys for the actor; cached on the database session (one request).
    The settings arrange the staff's interface: an administrator sees everything, and an
    account of an athlete has pages of its own that the club's defaults do not touch."""
    if actor.is_admin or actor.club_id is None or actor.is_system or actor.role == Role.ATHLETE:
        return frozenset()
    cache: dict[tuple[str, str | None], frozenset[str]] = session.info.setdefault(_CACHE_KEY, {})
    key = (actor.club_id, actor.user_id)
    if key not in cache:
        cache[key] = hidden_for(session, actor.club_id, actor.user_id)
    return cache[key]


def shown(session: Session, actor: Actor, key: str) -> bool:
    return key not in hidden_ui(session, actor)


def _blocked(path: str, prefixes: Iterable[str]) -> bool:
    return any(path == p or path.startswith(p.rstrip("/") + "/") for p in prefixes)


def _exempt(path: str, elements: dict[str, UiElement]) -> bool:
    return any(re.fullmatch(pattern, path) for el in elements.values() for pattern in el.allow)


def blocked_path(session: Session, actor: Actor, path: str) -> bool:
    hidden = hidden_ui(session, actor)
    if not hidden:
        return False
    # A list asks for each of its links: the elements are gathered once a session.
    elements: dict[str, UiElement] | None = session.info.get(_ELEMENTS_KEY)
    if elements is None:
        elements = session.info[_ELEMENTS_KEY] = _elements()
    if not any(_blocked(path, elements[k].paths) for k in hidden if k in elements):
        return False  # most paths: no need to try the exceptions of every element
    return not _exempt(path, elements)


def module_hidden(session: Session, actor: Actor, module: str) -> bool:
    """True when the administrator hid every menu entry of the module from the actor:
    the module is then treated as switched off for that user, wherever its routes live
    (e.g. insurance under ``/athletes/{id}/insurance``) and for what it adds to other
    pages (profile sections, widgets, the top bar)."""
    hidden = hidden_ui(session, actor)
    if not hidden:
        return False
    spec = registry.get(module)
    keys = spec.section_keys() if spec is not None else ()
    return bool(keys) and all(k in hidden for k in keys)


def blocked_request(session: Session, actor: Actor, module: str, path: str) -> bool:
    """What ``module_guard`` asks: is this request of ``module`` hidden from the actor?"""
    if blocked_path(session, actor, path):
        return True
    return module_hidden(session, actor, module) and not _exempt(path, _elements())


# ---- settings (administrators) --------------------------------------------------------


class UiSettingsService:
    def __init__(self, session: Session, club_id: str) -> None:
        self.session = session
        self.club_id = club_id

    def rows(self, user_id: str) -> dict[str, bool]:
        return {
            r.element: r.visible
            for r in self.session.scalars(
                select(UiSetting).where(
                    UiSetting.club_id == self.club_id, UiSetting.user_id == user_id
                )
            )
        }

    def set(self, element: str, user_id: str, visible: bool | None) -> None:
        """visible=None removes the row: club default shown / user follows the default."""
        if element not in _elements():
            raise KeyError(element)
        row = self.session.scalar(
            select(UiSetting).where(
                UiSetting.club_id == self.club_id,
                UiSetting.element == element,
                UiSetting.user_id == user_id,
            )
        )
        if visible is None or (user_id == DEFAULT and visible):
            if row is not None:
                self.session.delete(row)
        elif row is None:
            self.session.add(
                UiSetting(club_id=self.club_id, element=element, user_id=user_id, visible=visible)
            )
        else:
            row.visible = visible
        self.session.flush()
        self.session.info.pop(_CACHE_KEY, None)

    def reset_user(self, user_id: str) -> None:
        for row in self.session.scalars(
            select(UiSetting).where(UiSetting.club_id == self.club_id, UiSetting.user_id == user_id)
        ):
            self.session.delete(row)  # one by one, so the audit log records each
        self.session.flush()
        self.session.info.pop(_CACHE_KEY, None)
