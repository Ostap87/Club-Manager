"""Extension point owned by the profiles module.

``profile.tab``: modules add a tab to the user's own area ("Мій профіль"), e.g. the
notification settings. A contribution is any object with ``key``, ``label_key``,
``href``, ``icon`` and ``order`` attributes (:class:`ProfileTab` is the reference shape),
so a contributor does not have to import this module.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from sqlalchemy.orm import Session

from app.core.context import Actor
from app.core.modules.registry import ModuleAccess, registry

PROFILE_TAB = "profile.tab"


@dataclass(frozen=True)
class ProfileTab:
    key: str
    label_key: str
    href: str
    icon: str = "info"
    order: int = 100


def profile_tabs(db: Session, actor: Actor, path: str) -> list[dict[str, Any]]:
    """Tabs of the own-profile area enabled for the actor's club and role."""
    assert actor.club_id is not None
    access = ModuleAccess(db, actor.club_id)
    items = [
        tab
        for module, tab in registry.extensions(PROFILE_TAB)
        if access.is_enabled(module, actor.role)
    ]
    return [
        {
            "key": t.key,
            "label_key": t.label_key,
            "href": t.href,
            "icon": t.icon,
            "active": path == t.href,
        }
        for t in sorted(items, key=lambda t: t.order)
    ]
