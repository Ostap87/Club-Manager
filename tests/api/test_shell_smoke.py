"""The application shell on real pages: what no task of stage 2 changes. Every kind of
page opens and gets the context of the shell, a page with a theme control carries the
hook that switches the theme, and the routers of the shell are mounted (design:
docs/development/design/shell-and-home.md, section 7).

Nothing here names the layout: where things stand today is in test_shell_start_*.py,
which the tasks replace. This file is the coordinator's; no task edits it."""

from __future__ import annotations

from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.core.config import Settings
from tests.api.conftest_b import athlete, club
from tests.api.test_admin import set_level
from tests.api.test_portal import _athlete, _born, _invite, _join, _paths
from tests.conftest import Seed

SHELL_KEYS = ("brand", "search_scopes", "hints_on", "theme_pref", "user_menu", "user_photo")


def _renders(client: TestClient, path: str) -> None:
    r = client.get(path)
    assert r.status_code == 200, (path, r.status_code)
    for key in SHELL_KEYS:
        assert key in r.context, (path, key)
    # The hook of the contract: wherever the theme control lives, tests switch the theme
    # by clicking it (tests/e2e/test_storage_cloud.py).
    assert "data-theme-toggle" in r.text, path


def test_staff_pages_render_with_the_shell(
    admin_client: TestClient, coach_client: TestClient, seed: Seed
) -> None:
    north = club(admin_client, "Північ", [seed.coach.id])
    aid = athlete(admin_client, "Шевченко", north)
    assert set_level(admin_client, seed, "athlete.core", "read") == 204
    assert set_level(admin_client, seed, "attendance", "write") == 204
    pages = ("/", "/athletes", f"/athletes/{aid}", "/me", "/attendance")
    for path in (*pages, "/admin/users", "/admin/options", "/account/password"):
        _renders(admin_client, path)
    for path in pages:
        _renders(coach_client, path)


def test_cabinet_and_sign_in_pages_render_with_the_shell(
    app: FastAPI, client: TestClient, admin_client: TestClient
) -> None:
    aid = _athlete(admin_client, "Кабінетний", _born(20))
    cabinet = _join(app, _invite(admin_client, aid, "self")["url"], "cabinet")
    _renders(cabinet, "/my")
    _renders(client, "/login")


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
