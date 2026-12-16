"""The application shell on real pages: every kind of page still opens and gets the
context of the shell (design: docs/development/design/shell-and-home.md)."""

from __future__ import annotations

import re

from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.core.config import Settings
from tests.api.conftest_b import athlete, club
from tests.api.test_admin import set_level
from tests.api.test_portal import _athlete, _born, _invite, _join, _paths
from tests.conftest import Seed

SHELL_KEYS = ("brand", "search_scopes", "hints_on", "theme_pref", "user_menu", "user_photo")
SIDEBAR = re.compile(r'<aside class="sidebar".*?</aside>', re.S)


def _page(client: TestClient, path: str) -> str:
    r = client.get(path)
    assert r.status_code == 200, (path, r.status_code)
    for key in SHELL_KEYS:
        assert key in r.context, (path, key)
    return r.text


def test_staff_pages_render_with_the_shell(
    admin_client: TestClient, coach_client: TestClient, seed: Seed
) -> None:
    north = club(admin_client, "Північ", [seed.coach.id])
    aid = athlete(admin_client, "Шевченко", north)
    assert set_level(admin_client, seed, "athlete.core", "read") == 204
    assert set_level(admin_client, seed, "attendance", "write") == 204
    pages = ("/", "/athletes", f"/athletes/{aid}", "/me", "/attendance")
    for client, paths in (
        (admin_client, (*pages, "/admin/users", "/admin/options", "/account/password")),
        (coach_client, pages),
    ):
        for path in paths:
            html = _page(client, path)
            sidebar = SIDEBAR.search(html)
            assert sidebar, path
            # The menu, the home link and the search are where they were.
            assert 'aria-label="Головна навігація"' in sidebar.group(0), path
            assert "data-home-link" in sidebar.group(0), path
            assert "data-quick-search-open" in html and html.count('id="quick-search"') == 1, path
            assert 'id="main"' in html, path


def test_cabinet_and_sign_in_pages_render_with_the_shell(
    app: FastAPI, client: TestClient, admin_client: TestClient
) -> None:
    aid = _athlete(admin_client, "Кабінетний", _born(20))
    cabinet = _join(app, _invite(admin_client, aid, "self")["url"], "cabinet")
    html = _page(cabinet, "/my")
    assert SIDEBAR.search(html)
    # An account of an athlete has no search: neither the box nor the dialog.
    assert "data-quick-search-open" not in html and 'id="quick-search"' not in html
    html = _page(client, "/login")
    assert not SIDEBAR.search(html) and 'name="username"' in html


def test_routers_of_the_shell_are_mounted(settings: Settings) -> None:
    """The tasks of stage 2 add routes to their own router (the personal settings, the
    search, the logo); the application already includes each of them."""
    from app.core.db import get_db
    from app.core.web import account, branding, search
    from app.main import create_app

    routers = {"account": account.web, "search": search.web, "branding": branding.web}
    before = {name: list(router.routes) for name, router in routers.items()}
    for name, router in routers.items():
        router.add_api_route(f"/shell-probe/{name}", lambda: None, methods=["GET"])
    try:
        application = create_app(settings)
        found = {path for _method, path in _paths(application, {"GET"})}
        assert {f"/shell-probe/{name}" for name in routers} <= found
    finally:
        for name, router in routers.items():
            router.routes[:] = before[name]
        get_db().engine.dispose()
