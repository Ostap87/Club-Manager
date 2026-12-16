"""Where task A of stage 2 starts: the top bar, the user menu, the theme, the personal
settings (docs/development/design/shell-and-home.md, section 7).

The foundation task left these parts as they were, behind stubs with the final names.
Task A replaces this file with its own tests when it builds the real thing."""

from __future__ import annotations

import re

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

from app.core import personal, usermenu
from app.core.context import Actor, ClubContext
from app.core.i18n import get_translator
from app.core.models import Role
from app.core.modules.registry import registry
from app.core.rbac.service import PermissionService
from app.core.web.templating import templates
from tests.api.test_portal import _athlete, _born, _invite, _join
from tests.conftest import Seed

SIDEBAR = re.compile(r'<aside class="sidebar".*?</aside>', re.S)


def _admin(seed: Seed) -> Actor:
    return Actor(seed.admin.id, "admin", seed.club.id, Role.ADMIN)


def test_user_menu_and_theme_are_neutral(db: Session, seed: Seed, admin_client: TestClient) -> None:
    actor = _admin(seed)
    perms = PermissionService(db, actor)
    assert usermenu.build(db, actor, perms, get_translator("uk"), "/") == []
    assert usermenu.photo(db, actor) is None
    # Nobody has a saved theme, and nothing is kept yet: the device decides, as before.
    assert personal.theme(db, actor) == ""
    personal.set_theme(db, actor, "dark")
    db.commit()
    assert personal.theme(db, actor) == ""
    with pytest.raises(ValueError):
        personal.set_theme(db, actor, "blue")
    r = admin_client.get("/")
    context = r.context
    assert (context["user_menu"], context["user_photo"], context["theme_pref"]) == ([], None, "")
    assert '<html lang="uk" class="h-full" data-theme=""' in r.text
    assert "data-user-menu" not in r.text
    macro = templates().env.from_string(
        '{% from "core/partials/_user_menu.html" import user_menu with context %}'
        "[{{ user_menu() }}]"
    )
    assert macro.render() == "[]"


def test_profiles_module_is_wired_to_the_user_menu(app: FastAPI, db: Session, seed: Seed) -> None:
    found = registry.extensions(usermenu.USER_AVATAR_EXTENSION_POINT)
    assert [name for name, _item in found] == ["profiles"]
    avatar = found[0][1]
    assert isinstance(avatar, usermenu.UserAvatar)
    assert avatar.url(db, ClubContext(seed.club.id, _admin(seed))) is None
    # "My profile" is the only entry meant for the user menu.
    places = {n.href: n.place for spec in registry.all() for n in spec.nav}
    assert [href for href, place in places.items() if place != "sidebar"] == ["/me"]
    assert places["/me"] == "user"


def test_sidebar_keeps_my_profile_and_the_user_block(
    admin_client: TestClient, coach_client: TestClient
) -> None:
    """Until the user menu exists nobody loses a page or a button."""
    for client in (admin_client, coach_client):
        html = client.get("/").text
        found = SIDEBAR.search(html)
        assert found
        sidebar = found.group(0)
        assert 'href="/me"' in sidebar and "Мій профіль" in sidebar
        for hook in (
            'class="avatar"',
            "data-theme-toggle",
            'href="/account/password"',
            "data-manual-link",
            "data-install-open hidden",
            'action="/logout"',
        ):
            assert hook in sidebar, hook
    # The settings are still behind the gear, for an administrator only.
    assert "data-settings-gear" in admin_client.get("/").text
    assert "data-settings-gear" not in coach_client.get("/").text


def test_layout_is_the_sidebar_with_the_search_above_the_page(
    app: FastAPI, client: TestClient, admin_client: TestClient
) -> None:
    """Where the parts of the layout stand today; all of it is this task's to move."""
    for path in ("/", "/athletes", "/admin/users", "/account/password"):
        html = admin_client.get(path).text
        found = SIDEBAR.search(html)
        assert found, path
        assert 'aria-label="Головна навігація"' in found.group(0), path
        assert "data-home-link" in found.group(0), path
        assert 'id="main"' in html, path
        # The layout asks the search macros for a trigger and, once, for the dialog.
        assert "data-quick-search-open" in html and html.count('id="quick-search"') == 1, path
    aid = _athlete(admin_client, "Кабінетний", _born(20))
    cabinet = _join(app, _invite(admin_client, aid, "self")["url"], "cabinet")
    assert SIDEBAR.search(cabinet.get("/my").text)
    assert not SIDEBAR.search(client.get("/login").text)
