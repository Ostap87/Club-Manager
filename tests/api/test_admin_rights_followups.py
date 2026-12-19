"""The follow-ups of the administrators' rights (roles.md §10.7, owner's decision of
18.12.2026): the super-administrator is nobody else's to see, restoring a record from a
module's page needs the trash right, the history needs the audit right, and "read" shows
values, never forms."""

from __future__ import annotations

import re

from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

from app.core.rbac.admin_rights import module_area_right, module_restore_right
from app.core.rbac.permissions import Level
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
_LAYOUT_POSTS = {"/logout", "/nav/pin"}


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


# ---- 3. the history needs the audit right ----------------------------------------------


def test_history_needs_the_audit_right(
    app: FastAPI, admin_client: TestClient, db: Session, seed: Seed
) -> None:
    deputy_id = _staff(admin_client, db, "deputy", "admin")
    deputy = _signed_in(app, "deputy")
    one = athlete(admin_client, "Hist", None)
    widgets = "/api/v1/dashboard/widgets"
    assert 'data-block="changes"' in deputy.get(f"/athletes/{one}").text  # the default: read
    assert "recent_changes" in {w["key"] for w in deputy.get(widgets).json()}
    _give(admin_client, deputy_id, "admin.audit", "none")
    page = deputy.get(f"/athletes/{one}")
    assert page.status_code == 200 and 'data-block="changes"' not in page.text
    assert "recent_changes" not in {w["key"] for w in deputy.get(widgets).json()}
    r = deputy.put(widgets, json={"enabled": ["recent_changes"]})
    assert r.status_code == 200 and "recent_changes" not in {w["key"] for w in r.json()}
    assert "dashboard.recent_changes" not in deputy.get("/").text
    _refused(deputy.get("/admin/audit"))
    # The super-administrator keeps it.
    assert 'data-block="changes"' in admin_client.get(f"/athletes/{one}").text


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
