"""Stage 2, task A: the top bar, the user menu, the theme, «Мої налаштування» and the
help dialog (docs/development/design/shell-and-home.md, sections 2.1-2.3, 2.9, 2.10)."""

from __future__ import annotations

import re

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

from app.core import hints, personal
from app.core.context import Actor
from app.core.models import Role
from tests.api.test_portal import _athlete, _born, _invite, _join
from tests.api.test_ui_config import ui_set
from tests.conftest import Seed, add_user, page_csrf

SIDEBAR = re.compile(r'<aside class="sidebar".*?</aside>', re.S)
MENU = re.compile(r'<div id="user-menu".*?</form>\s*</div>', re.S)
ITEM = re.compile(r'data-user-menu-item="([^"]+)"')


def _menu(html: str) -> str:
    found = MENU.search(html)
    assert found, "no user menu"
    return found.group(0)


def _items(html: str) -> list[str]:
    return ITEM.findall(_menu(html))


def _cabinet(app: FastAPI, admin: TestClient) -> TestClient:
    aid = _athlete(admin, "Кабінетний", _born(20))
    return _join(app, _invite(admin, aid, "self")["url"], "cabinet")


def test_menu_items_by_role(
    app: FastAPI, admin_client: TestClient, coach_client: TestClient
) -> None:
    every = ["settings", "help-here", "manual", "install", "logout"]
    admin = admin_client.get("/").text
    assert _items(admin) == [
        "profile",
        "settings",
        "club-settings",
        "help-here",
        "manual",
        "install",
        "logout",
    ]
    assert 'href="/admin"' in _menu(admin)
    # The role under the name comes from the same wording as the rest of the program.
    assert "data-user-role>Головний адміністратор<" in admin
    coach = coach_client.get("/").text
    assert _items(coach) == ["profile", *every]
    assert "data-user-role>Тренер<" in coach
    # A cabinet has its profile as its own first page, and no help dialog.
    cabinet = _cabinet(app, admin_client).get("/my").text
    assert _items(cabinet) == ["settings", "manual", "install", "logout"]
    assert "data-theme-choice" in _menu(cabinet)


def test_my_profile_moves_from_the_sidebar_to_the_menu(
    admin_client: TestClient, coach_client: TestClient
) -> None:
    for client in (admin_client, coach_client):
        html = client.get("/").text
        sidebar = SIDEBAR.search(html)
        assert sidebar
        for hook in (
            'href="/me"',
            'class="avatar"',
            "data-theme-toggle",
            'action="/logout"',
            "data-manual-link",
        ):
            assert hook not in sidebar.group(0), hook
        assert 'href="/me"' in _menu(html)
        assert html.count("data-home-link") == 2
        assert "data-settings-gear" not in html
        assert client.get("/me").status_code == 200
    me = coach_client.get("/me").text
    assert 'nav-link-active" data-user-menu-item="profile" aria-current="page"' in me


def test_coach_has_no_link_to_the_club_settings(
    admin_client: TestClient, coach_client: TestClient
) -> None:
    for path in ("/", "/me", "/account/settings", "/account/password", "/help"):
        r = coach_client.get(path)
        assert r.status_code == 200, path
        assert 'href="/admin"' not in r.text, path
        assert "data-settings-gear" not in r.text, path
    for path in ("/", "/admin", "/admin/users", "/account/settings"):
        assert "data-settings-gear" not in admin_client.get(path).text, path
    # «Налаштування клубу» is the current page on /admin but not on the change log.
    assert (
        'data-user-menu-item="club-settings" aria-current="page"'
        in admin_client.get("/admin/users").text
    )
    assert (
        'data-user-menu-item="club-settings" aria-current'
        not in admin_client.get("/admin/changes").text
    )


def test_hiding_coaches_keeps_my_profile(
    admin_client: TestClient, coach_client: TestClient
) -> None:
    ui_set(admin_client, "nav:/coaches", False)
    html = coach_client.get("/").text
    assert 'href="/coaches"' not in html
    assert _items(html)[0] == "profile"
    assert coach_client.get("/me").status_code == 200


def test_temporary_password_leaves_only_the_theme_and_sign_out(
    app: FastAPI, db: Session, seed: Seed
) -> None:
    add_user(db, seed.club, "fresh", "Fresh-Pass-2026!", Role.COACH, must_change=True)
    with TestClient(app) as c:
        token = page_csrf(c)
        r = c.post(
            "/login",
            data={
                "username": "fresh",
                "password": "Fresh-Pass-2026!",
                "csrf_token": token,
                "next": "/",
            },
        )
        html = c.get("/account/password").text
        assert _items(html) == ["logout"]
        assert html.count("data-theme-choice") == 3
        for hook in (
            "data-quick-search-open",
            "data-help-open",
            "data-account-tabs",
            "data-topbar=",
        ):
            assert hook not in html, hook
        assert r.status_code == 200


def test_settings_page_for_every_role(
    app: FastAPI, admin_client: TestClient, coach_client: TestClient
) -> None:
    for client in (admin_client, coach_client):
        html = client.get("/account/settings").text
        assert "<h1" in html and "Мої налаштування" in html
        assert "data-account-tabs" in html and 'href="/account/password"' in html
        assert 'name="theme" value="auto" class="sr-only" data-theme-choice="auto" checked' in html
        assert "data-hints-toggle checked" in html and "data-tours-reset" in html
        assert 'data-user-menu-item="settings" aria-current="page"' in html
    pw = coach_client.get("/account/password").text
    assert "data-account-tabs" in pw and "Відновлення пароля" in pw
    assert "data-recovery-no-email" in pw
    assert "data-account-tabs" in coach_client.get("/account/2fa").text
    cabinet = _cabinet(app, admin_client)
    page = cabinet.get("/account/settings")
    assert page.status_code == 200
    assert "data-hints-toggle" in page.text
    assert "data-tours-toggle" not in page.text and "data-tours-reset" not in page.text
    assert cabinet.post("/account/settings", data={"tours": "0"}).status_code == 403


def test_theme_is_kept_per_account(
    admin_client: TestClient, coach_client: TestClient, db: Session, seed: Seed
) -> None:
    r = coach_client.post("/account/settings", data={"theme": "dark"})
    assert r.status_code == 204
    assert "Збережено" in r.headers["HX-Trigger"].encode().decode("unicode_escape")
    coach = coach_client.get("/").text
    assert 'data-theme="dark"' in coach
    assert re.search(
        r'aria-checked="true"\s+class="[^"]*segmented-active" data-theme-choice="dark"', coach
    )
    assert 'data-theme=""' in admin_client.get("/").text
    assert personal.theme(db, Actor(seed.coach.id, "coach", seed.club.id, Role.COACH)) == "dark"
    assert coach_client.post("/account/settings", data={"theme": "blue"}).status_code == 422
    assert coach_client.post("/account/settings", data={}).status_code == 422
    assert 'data-theme="dark"' in coach_client.get("/").text


def test_hints_and_tours_switches_save(
    coach_client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    saved: list[bool] = []
    monkeypatch.setattr(hints, "set_enabled", lambda db, actor, on: saved.append(on))
    # The hidden "0" comes first; a switched-on checkbox adds "1" after it.
    assert coach_client.post("/account/settings", data={"hints": ["0", "1"]}).status_code == 204
    assert coach_client.post("/account/settings", data={"hints": "0"}).status_code == 204
    assert saved == [True, False]
    assert coach_client.post("/account/settings", data={"hints": "x"}).status_code == 422
    assert coach_client.post("/account/settings", data={"tours": "0"}).status_code == 204
    assert "data-tours-toggle>" in coach_client.get("/account/settings").text
    assert coach_client.post("/account/settings", data={"tours": ["0", "1"]}).status_code == 204
    assert "data-tours-toggle checked" in coach_client.get("/account/settings").text


def test_settings_post_needs_the_csrf_token(coach_client: TestClient) -> None:
    token = coach_client.headers.pop("X-CSRF-Token")
    assert coach_client.post("/account/settings", data={"theme": "dark"}).status_code == 403
    coach_client.headers["X-CSRF-Token"] = token
    assert 'data-theme=""' in coach_client.get("/").text


def test_logout_without_a_token_keeps_the_session(coach_client: TestClient) -> None:
    token = coach_client.headers.pop("X-CSRF-Token")
    r = coach_client.post("/logout", follow_redirects=False)
    assert r.status_code == 403
    assert coach_client.get("/api/v1/auth/me").status_code == 200
    coach_client.headers["X-CSRF-Token"] = token
    menu = _menu(coach_client.get("/").text)
    assert 'action="/logout"' in menu and 'name="csrf_token"' in menu


def test_help_dialog_is_about_this_page(admin_client: TestClient) -> None:
    html = admin_client.get("/athletes").text
    assert "Допомога на цій сторінці" in html
    assert 'href="/account/settings" data-help-settings' in html
    assert 'action="/tours/auto"' not in html
    # «?» in the bar from 640 px; on a phone it is an item of the user menu.
    assert 'class="btn-icon max-sm:hidden" data-help-open data-guide="help"' in html
    assert 'data-user-menu-item="help-here" data-help-open data-guide="help"' in html
