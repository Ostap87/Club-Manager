"""The follow-ups of the administrators' rights (roles.md §10.7, owner's decision of
18.12.2026): the super-administrator is nobody else's to see, restoring a record from a
module's page needs the trash right, the history needs the audit right, and "read" shows
values, never forms."""

from __future__ import annotations

import re

from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.context import Actor, ClubContext
from app.core.i18n import get_translator
from app.core.models import Role
from app.core.rbac.admin_rights import kept_hidden, module_area_right, module_restore_right
from app.core.rbac.permissions import Level
from app.core.rbac.service import PermissionService
from app.modules.dashboard.widgets import team
from app.modules.helpers.service import HelperService
from app.modules.notifications.service import RuleService
from app.modules.profiles.service import CoachService
from app.modules.teams.service import TeamService
from app.modules.telegram_hub.models import TgClubSettings
from tests.api.conftest_b import athlete
from tests.api.test_admin_rights import RIGHTS, _refused, _routes, _signed_in, _staff
from tests.conftest import Seed


def _give(admin: TestClient, user_id: str, right: str, level: str) -> None:
    r = admin.put(RIGHTS, json={"user_id": user_id, "right": right, "level": level})
    assert r.status_code == 200, r.text


def _posts(html: str) -> int:
    return html.count('method="post"') + html.count("hx-post=")


def _post_targets(html: str) -> set[str]:
    """Where the page's forms and HTMX controls send a change to."""
    forms = re.findall(r'<form\b[^>]*\bmethod="post"[^>]*\baction="([^"]*)"', html)
    forms += re.findall(r'<form\b[^>]*\baction="([^"]*)"[^>]*\bmethod="post"', html)
    return set(forms) | set(re.findall(r'\bhx-(?:post|put|patch|delete)="([^"]*)"', html))


# What the layout around every page posts to (signing out, pinning a menu entry).
_LAYOUT_POSTS = {"/logout", "/nav/pin", "/account/2fa/later"}


# ---- 1. the super-administrator is not listed for other administrators ------------------


def test_other_admins_never_see_the_superadmin(
    app: FastAPI, admin_client: TestClient, db: Session, seed: Seed
) -> None:
    _staff(admin_client, db, "deputy", "admin")
    deputy = _signed_in(app, "deputy")
    root = seed.admin
    listed = {u["id"] for u in deputy.get("/api/v1/admin/users").json()}
    assert root.id not in listed and listed
    assert root.id in {u["id"] for u in admin_client.get("/api/v1/admin/users").json()}
    r = deputy.patch(
        f"/api/v1/admin/users/{root.id}", json={"display_name": "X", "is_active": True}
    )
    assert r.status_code in (403, 404), r.text
    assert deputy.get(f"/admin/users/{root.id}").status_code == 404
    assert f'data-user-card="{root.username}"' not in deputy.get("/admin/users").text
    assert f'data-user-card="{root.username}"' in admin_client.get("/admin/users").text
    found = deputy.get("/search", params={"scope": "users", "q": root.username}).text
    assert f"/admin/users/{root.id}" not in found
    assert root.id not in deputy.get("/api/v1/auth/2fa/users").text
    assert f"/admin/2fa/{root.id}/reset" not in deputy.get("/admin/2fa").text
    assert root.id in admin_client.get("/api/v1/auth/2fa/users").text


def test_the_superadmin_is_not_found_by_id_either(
    app: FastAPI, admin_client: TestClient, db: Session, seed: Seed
) -> None:
    _staff(admin_client, db, "deputy", "admin")
    deputy = _signed_in(app, "deputy")
    root = seed.admin
    listed = deputy.get("/api/v1/admin/users", params={"include_deleted": True}).json()
    assert root.id not in {u["id"] for u in listed}
    users = f"/api/v1/admin/users/{root.id}"
    assert deputy.post(f"{users}/password", json={"password": "Xx-123456789"}).status_code == 404
    assert deputy.post(f"{users}/revoke-sessions").status_code == 404
    assert deputy.delete(users).status_code == 404
    assert deputy.post(f"{users}/restore").status_code == 404
    # Resetting his two-step sign-in answers as for an account that does not exist.
    assert deputy.post(f"/api/v1/auth/2fa/users/{root.id}/reset").status_code == 404
    assert deputy.post(f"/admin/2fa/{root.id}/reset").status_code == 404
    assert deputy.post("/api/v1/auth/2fa/users/nobody/reset").status_code == 404


def test_the_superadmin_still_sees_himself(admin_client: TestClient, seed: Seed) -> None:
    root = seed.admin
    own = admin_client.get(f"/admin/users/{root.id}")
    assert own.status_code == 200 and root.username in own.text
    assert any(u["id"] == root.id for u in admin_client.get("/api/v1/admin/users").json())
    found = admin_client.get("/search", params={"scope": "users", "q": root.username}).text
    assert f"/admin/users/{root.id}" in found
    assert root.username in admin_client.get("/admin/2fa").text


# ---- 2. restoring from a module's page needs the trash right ---------------------------


def test_every_module_restore_needs_the_trash_right(app: FastAPI) -> None:
    restores = [
        (path, method)
        for path, methods, deps in _routes(app)
        for method in methods
        if path.endswith("/restore") and "require_module_area" in deps
    ]
    assert len(restores) >= 10
    for path, method in restores:
        if module_area_right(method, path) == ("admin.options", Level.WRITE) and "/cloud" in path:
            assert module_restore_right(method, path) is None, path  # a file, not a record
            continue
        assert module_restore_right(method, path) == ("admin.trash", Level.WRITE), path
    assert module_restore_right("GET", "/athletes/x/restore") is None


def test_restoring_an_athlete_needs_the_trash_right(
    app: FastAPI, admin_client: TestClient, db: Session, seed: Seed
) -> None:
    deputy_id = _staff(admin_client, db, "deputy", "admin")
    deputy = _signed_in(app, "deputy")
    gone = athlete(admin_client, "Gone", None)
    assert admin_client.delete(f"/api/v1/athletes/{gone}").status_code == 204
    _give(admin_client, deputy_id, "admin.trash", "read")
    page = deputy.get(f"/athletes/{gone}")
    assert page.status_code == 200 and f'action="/athletes/{gone}/restore"' not in page.text
    _refused(deputy.post(f"/athletes/{gone}/restore"))
    _refused(deputy.post(f"/api/v1/athletes/{gone}/restore"))
    _give(admin_client, deputy_id, "admin.trash", "none")
    _refused(deputy.post(f"/api/v1/athletes/{gone}/restore"))
    _give(admin_client, deputy_id, "admin.trash", "write")
    assert f'action="/athletes/{gone}/restore"' in deputy.get(f"/athletes/{gone}").text
    assert deputy.post(f"/api/v1/athletes/{gone}/restore").status_code == 200


def test_the_trash_at_read_offers_no_restore(
    app: FastAPI, admin_client: TestClient, db: Session, seed: Seed
) -> None:
    deputy_id = _staff(admin_client, db, "deputy", "admin")
    deputy = _signed_in(app, "deputy")
    gone = athlete(admin_client, "Binned", None)
    assert admin_client.delete(f"/api/v1/athletes/{gone}").status_code == 204
    restore = f'action="/admin/trash/athlete/{gone}/restore"'
    _give(admin_client, deputy_id, "admin.trash", "read")
    page = deputy.get("/admin/trash")
    assert page.status_code == 200 and "Binned" in page.text and restore not in page.text
    _refused(deputy.post(f"/admin/trash/athlete/{gone}/restore"))
    _give(admin_client, deputy_id, "admin.trash", "write")
    assert restore in deputy.get("/admin/trash").text


# ---- 3. the short history is every administrator's, the full log is not ------------------


def test_history_is_every_administrators_and_its_link_the_superadministrators(
    app: FastAPI, admin_client: TestClient, db: Session, seed: Seed
) -> None:
    _staff(admin_client, db, "deputy", "admin")
    deputy = _signed_in(app, "deputy")
    one = athlete(admin_client, "Hist", None)
    widgets = "/api/v1/dashboard/widgets"
    page = deputy.get(f"/athletes/{one}").text
    assert 'data-block="changes"' in page and "/admin/audit?" not in page
    assert "recent_changes" in {w["key"] for w in deputy.get(widgets).json()}
    r = deputy.put(widgets, json={"enabled": ["recent_changes"]})
    assert r.status_code == 200
    home = deputy.get("/").text
    assert 'id="w-recent_changes"' in home and 'href="/admin/audit"' not in home
    for path in ("/admin/audit", "/api/v1/admin/audit", "/admin/audit/export"):
        assert deputy.get(path).status_code == 403, path
    # The super-administrator opens the full log from both.
    page = admin_client.get(f"/athletes/{one}").text
    assert f'href="/admin/audit?entity_type=athlete&entity_id={one}"' in page
    admin_client.put(widgets, json={"enabled": ["recent_changes"]})
    assert 'href="/admin/audit"' in admin_client.get("/").text


# ---- 4. "read" shows values, not forms --------------------------------------------------


def test_read_level_renders_no_forms(
    app: FastAPI, admin_client: TestClient, db: Session, seed: Seed
) -> None:
    deputy_id = _staff(admin_client, db, "deputy", "admin")
    other = _staff(admin_client, db, "other", "coach")
    deputy = _signed_in(app, "deputy")
    for right in ("admin.options", "admin.interface", "admin.modules"):
        _give(admin_client, deputy_id, right, "read")
    _give(admin_client, deputy_id, "admin.users", "read")
    pages = (
        "/admin/users",
        f"/admin/users/{other}",
        "/admin/permissions",
        "/admin/interface",
        "/admin/modules",
        "/admin/options",
        "/admin/2fa",
        "/admin/notifications",
        "/admin/club-mail",
        "/admin/cloud",
        "/admin/telegram",
    )
    read: dict[str, int] = {}
    for path in pages:
        r = deputy.get(path)
        assert r.status_code == 200, path
        assert "data-read-only" in r.text, path
        assert _post_targets(r.text) <= _LAYOUT_POSTS, path
        read[path] = _posts(r.text)
    perms = deputy.get("/admin/permissions").text
    assert "data-level" in perms and 'hx-post="/admin/permissions' not in perms
    assert 'action="/admin/options' not in deputy.get("/admin/options").text
    assert 'action="/admin/telegram/templates/' not in deputy.get("/admin/telegram").text
    assert "data-option-value" in deputy.get("/admin/options").text
    for right in ("admin.options", "admin.interface", "admin.modules", "admin.permissions"):
        _give(admin_client, deputy_id, right, "write")
    _give(admin_client, deputy_id, "admin.users", "write")
    for path in pages:
        r = deputy.get(path)
        assert "data-read-only" not in r.text, path
        assert _posts(r.text) >= read[path], path
        if path != "/admin/2fa":  # nobody there has the two-step sign-in to reset
            assert _posts(r.text) > read[path], path


def test_only_the_super_administrator_changes_the_club_mail(
    app: FastAPI, admin_client: TestClient, db: Session, seed: Seed
) -> None:
    """An administrator with the settings right sees the values and sends a test letter;
    the saved settings keep working."""
    api = "/api/v1/notifications/club-mail"
    body = {
        "preset": "custom",
        "host": "smtp.example.com",
        "port": 587,
        "security": "starttls",
        "address": "club@example.com",
        "password": "secret-app-pw",
    }
    assert admin_client.put(api, json=body).status_code == 200
    before = admin_client.get(api).json()
    deputy_id = _staff(admin_client, db, "deputy", "admin")
    _give(admin_client, deputy_id, "admin.options", "write")
    deputy = _signed_in(app, "deputy")
    for change in (
        {"host": "smtp.other.example"},
        {"port": 2525},
        {"username": "other"},
        {"address": "other@example.com"},
        {"password": "another-secret"},
        {},
    ):
        r = deputy.put(api, json={**body, **change})
        assert r.status_code == 403, change
        assert r.json()["message"] == "notifications.mail.error.server_locked"
        r = deputy.post("/admin/club-mail", data={**body, **change}, follow_redirects=False)
        assert r.status_code == 403, change
    assert admin_client.get(api).json() == before and before["configured"] is True

    page = deputy.get("/admin/club-mail").text
    assert "data-club-mail-locked" in page and "data-club-mail-save" not in page
    assert "smtp.example.com" in page and "secret-app-pw" not in page
    assert "data-club-mail-test" in page
    assert deputy.post(f"{api}/test").status_code == 200
    page = admin_client.get("/admin/club-mail").text
    assert "data-club-mail-locked" not in page and "data-club-mail-save" in page
    _give(admin_client, deputy_id, "admin.options", "read")
    page = deputy.get("/admin/club-mail").text
    assert "data-club-mail-locked" in page and "data-club-mail-test" not in page


# ---- the super-administrator in the modules' counts and pickers ---------------------


def test_modules_never_show_the_superadmin_to_others(
    app: FastAPI, admin_client: TestClient, db: Session, seed: Seed
) -> None:
    deputy_id = _staff(admin_client, db, "deputy", "admin")
    root = seed.admin
    owner = Actor(root.id, None, seed.club.id, Role.ADMIN, is_superadmin=True)
    other = Actor(deputy_id, None, seed.club.id, Role.ADMIN)
    # The home page's team widget counts the administrators the users page lists.
    assert team(db, ClubContext(seed.club.id, owner))["admins"] == 2
    assert team(db, ClubContext(seed.club.id, other))["admins"] == 1
    # The pickers of people: helpers' sharing, team staff, coaches, notification recipients.
    for actor, seen in ((owner, True), (other, False)):
        ctx = ClubContext(seed.club.id, actor)
        perms = PermissionService(db, actor)
        picked = {
            "helpers": {u.id for u in HelperService(db, ctx).share_candidates()},
            "teams": {
                u.id for u in TeamService(db, ctx, perms, get_translator("uk")).staff_users()
            },
            "coaches": {u.id for u in CoachService(db, ctx).club_users()},
            "rules": {u.id for u in RuleService(db, ctx, perms).users()},
        }
        for where, ids in picked.items():
            if where != "helpers" or actor is other:  # nobody shares with himself
                assert (root.id in ids) is seen, (where, actor.user_id)
            assert deputy_id in ids or where == "helpers", where
    # Telegram: the page of who sees unknown senders, and its saving keeps him.
    assert root.id in admin_client.get("/admin/telegram").text
    r = admin_client.post("/admin/telegram/settings", data={"unlinked_user_ids": [root.id]})
    assert r.status_code in (200, 303), r.text
    _give(admin_client, deputy_id, "admin.options", "write")
    deputy = _signed_in(app, "deputy")
    assert root.id not in deputy.get("/admin/telegram").text
    r = deputy.post("/admin/telegram/settings", data={"unlinked_user_ids": [deputy_id]})
    assert r.status_code in (200, 303), r.text
    db.expire_all()
    row = db.scalar(select(TgClubSettings).where(TgClubSettings.club_id == seed.club.id))
    assert row is not None and set(row.unlinked_user_ids) == {root.id, deputy_id}
    # Only what the actor cannot see is kept.
    assert kept_hidden(db, other, [root.id, deputy_id, None]) == [root.id]
    assert kept_hidden(db, owner, [root.id]) == []
