"""Admin area: users, permission matrix, module toggles, RBAC on module routes, audit."""

from __future__ import annotations

import json
import re
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select, text
from sqlalchemy.exc import DatabaseError
from sqlalchemy.orm import Session

from app.core.admin.audit_view import AuditView
from app.core.audit.labels import field_key
from app.core.models import AuditLog, User
from tests.conftest import Seed, page_csrf


def set_level(client: TestClient, seed: Seed, resource: str, level: str) -> int:
    body = {"user_id": seed.coach.id, "resource": resource, "level": level}
    return client.put("/api/v1/admin/permissions", json=body).status_code


# ---- users ------------------------------------------------------------------------------


def test_admin_creates_coach_with_temporary_password(admin_client: TestClient) -> None:
    r = admin_client.post(
        "/api/v1/admin/users",
        json={
            "username": "Coach.Ivan",
            "display_name": "Іван",
            "role": "coach",
            "password": "Lelek-Chaika-58",
        },
    )
    assert r.status_code == 201, r.text
    assert r.json()["username"] == "coach.ivan"
    assert r.json()["role"] == "coach"


def test_create_user_validation(admin_client: TestClient) -> None:
    bad = {"username": "x", "display_name": "", "role": "god", "password": "short"}
    r = admin_client.post("/api/v1/admin/users", json=bad)
    assert r.status_code == 422
    assert set(r.json()["detail"]["errors"]) >= {"role", "password"}


def test_web_create_user_shows_errors_in_html(admin_client: TestClient) -> None:
    r = admin_client.post(
        "/admin/users",
        data={"username": "petro", "display_name": "Петро", "role": "coach", "password": "x"},
    )
    assert r.status_code == 400
    assert "text/html" in r.headers["content-type"]


def test_admin_guards(admin_client: TestClient, seed: Seed) -> None:
    # Cannot delete yourself or the super-admin; deleting a coach is a soft delete.
    assert admin_client.delete(f"/api/v1/admin/users/{seed.admin.id}").status_code == 422
    assert admin_client.delete(f"/api/v1/admin/users/{seed.coach.id}").status_code == 204
    users = admin_client.get("/api/v1/admin/users?include_deleted=true").json()
    coach = next(u for u in users if u["id"] == seed.coach.id)
    assert coach["deleted"] is True
    r = admin_client.post(f"/api/v1/admin/users/{seed.coach.id}/restore")
    assert r.status_code == 204


def test_deleted_user_cannot_log_in(
    admin_client: TestClient, client: TestClient, seed: Seed
) -> None:
    admin_client.delete(f"/api/v1/admin/users/{seed.coach.id}")
    r = client.post(
        "/api/v1/auth/login", json={"username": "coach", "password": "Coach-Pass-2026!"}
    )
    assert r.status_code == 400


def test_coach_cannot_reach_admin(coach_client: TestClient) -> None:
    assert coach_client.get("/api/v1/admin/users").status_code == 403
    assert coach_client.get("/admin/users").status_code == 403


# ---- permission matrix ------------------------------------------------------------------


def test_matrix_levels_drive_module_api(
    admin_client: TestClient, coach_client: TestClient, seed: Seed
) -> None:
    items = "/api/v1/sample/items"
    assert coach_client.get(items).status_code == 403  # default: none

    assert set_level(admin_client, seed, "sample.item", "read") == 204
    assert coach_client.get(items).status_code == 200
    assert coach_client.post(items).status_code == 403

    assert set_level(admin_client, seed, "sample.item", "propose") == 204
    assert coach_client.post(items).json() == {"decision": "propose"}

    assert set_level(admin_client, seed, "sample.item", "write") == 204
    assert coach_client.post(items).json() == {"decision": "allow"}
    # Coaches can never delete, whatever the matrix says.
    assert coach_client.delete(f"{items}/1").status_code == 403
    assert admin_client.delete(f"{items}/1").status_code == 204


def test_matrix_rejects_invalid_grants(admin_client: TestClient, seed: Seed) -> None:
    assert set_level(admin_client, seed, "sample.secret", "read") == 422  # admin only
    assert set_level(admin_client, seed, "sample.flag", "propose") == 422  # no propose
    assert set_level(admin_client, seed, "sample.item", "owner") == 422
    body = {"user_id": seed.admin.id, "resource": "sample.item", "level": "read"}
    assert admin_client.put("/api/v1/admin/permissions", json=body).status_code == 422


def test_matrix_change_is_audited(admin_client: TestClient, seed: Seed, db: Session) -> None:
    set_level(admin_client, seed, "sample.item", "read")
    set_level(admin_client, seed, "sample.item", "write")
    rows = list(
        db.scalars(
            select(AuditLog)
            .where(AuditLog.entity_type == "permission_grant")
            .order_by(AuditLog.created_at)
        )
    )
    assert [r.action for r in rows] == ["create", "update"]
    assert rows[1].changes is not None
    assert rows[1].changes["level"] == ["read", "write"]
    assert rows[1].actor_id == seed.admin.id


def test_matrix_page_renders(admin_client: TestClient, seed: Seed) -> None:
    r = admin_client.get("/admin/permissions")
    assert r.status_code == 200
    assert "Тестові записи" in r.text
    assert "Секрет" not in r.text  # admin-only resources are not in the matrix


def test_nav_follows_permissions(
    admin_client: TestClient, coach_client: TestClient, seed: Seed
) -> None:
    assert 'href="/sample"' not in coach_client.get("/").text
    set_level(admin_client, seed, "sample.item", "read")
    assert 'href="/sample"' in coach_client.get("/").text


# ---- module toggles ---------------------------------------------------------------------


def test_disabled_module_disappears(
    admin_client: TestClient, coach_client: TestClient, seed: Seed
) -> None:
    set_level(admin_client, seed, "sample.item", "read")
    items = "/api/v1/sample/items"

    toggle = {"module": "sample", "role": "coach", "enabled": False}
    assert admin_client.put("/api/v1/admin/modules", json=toggle).status_code == 204
    assert coach_client.get(items).status_code == 404
    assert admin_client.get(items).status_code == 200
    assert "sample" not in coach_client.get("/api/v1/auth/me").json()["modules"]

    toggle = {"module": "sample", "role": "*", "enabled": False}
    assert admin_client.put("/api/v1/admin/modules", json=toggle).status_code == 204
    assert admin_client.get(items).status_code == 404


def test_core_modules_cannot_be_toggled(admin_client: TestClient) -> None:
    toggle = {"module": "dashboard", "role": "*", "enabled": False}
    assert admin_client.put("/api/v1/admin/modules", json=toggle).status_code == 422


# ---- audit ------------------------------------------------------------------------------


def test_login_and_user_creation_are_audited(admin_client: TestClient, seed: Seed) -> None:
    admin_client.post(
        "/api/v1/admin/users",
        json={
            "username": "olena",
            "display_name": "Олена",
            "role": "coach",
            "password": "Lelek-Chaika-58",
        },
    )
    rows = admin_client.get("/api/v1/admin/audit").json()
    actions = {(r["action"], r["entity_type"]) for r in rows}
    assert ("login", "user") in actions
    assert ("create", "user") in actions
    created = next(r for r in rows if r["action"] == "create" and r["entity_type"] == "user")
    assert "password_hash" not in (created["changes"] or {})


def test_audit_log_is_append_only(admin_client: TestClient, db: Session) -> None:
    assert db.scalar(select(AuditLog.id)) is not None
    with pytest.raises(DatabaseError):
        db.execute(text("UPDATE audit_log SET action = 'x'"))
    db.rollback()
    with pytest.raises(DatabaseError):
        db.execute(text("DELETE FROM audit_log"))
    db.rollback()


def test_user_update_audit_has_field_diff(
    admin_client: TestClient, seed: Seed, db: Session
) -> None:
    r = admin_client.patch(
        f"/api/v1/admin/users/{seed.coach.id}",
        json={"display_name": "Coach Renamed", "role": "coach", "is_active": True},
    )
    assert r.status_code == 200
    row = db.scalar(
        select(AuditLog).where(
            AuditLog.entity_type == "user",
            AuditLog.action == "update",
            AuditLog.entity_id == seed.coach.id,
        )
    )
    assert row is not None and row.changes is not None
    assert row.changes["display_name"] == ["Coach", "Coach Renamed"]
    assert db.get(User, seed.coach.id) is not None


def test_audit_details_name_fields_and_print_moments_like_the_pages(
    admin_client: TestClient,
) -> None:
    from tests.api.conftest_b import athlete, club

    home = club(admin_client, "Аудит")
    who = athlete(admin_client, "Журнальний", home)
    r = admin_client.patch(f"/api/v1/athletes/{who}", json={"last_name": "Змінений"})
    assert r.status_code == 200, r.text
    assert admin_client.delete(f"/api/v1/athletes/{who}").status_code in (200, 204)
    html = admin_client.get(f"/admin/audit?entity_type=athlete&entity_id={who}").text
    assert ">Прізвище</th>" in html and "last_name" not in html
    shown = re.sub(r'datetime="[^"]*"', "", html)  # machine-readable attribute only
    assert not re.search(r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}", shown)  # no ISO moments

    catalog = {"athletes.field.weight_kg": "Вага", "lessons.field.title": "Назва"}
    view = AuditView(
        SimpleNamespace(catalog=catalog),  # type: ignore[arg-type]
        lambda d: f"dt:{d:%d.%m.%Y %H:%M}",
        lambda d: f"d:{d:%d.%m.%Y}",
    )
    assert field_key("athlete_weight", "weight_kg", catalog.__contains__) == (
        "athletes.field.weight_kg"
    )
    assert field_key("athlete", "secret_column", catalog.__contains__) is None
    assert view.when("2026-12-16T11:34:05+00:00") == "dt:16.12.2026 11:34"
    # Naive text: a UTC column (SQLite gives it back so) is converted, a wall-clock
    # column (TeamLeg.starts_at) and an unknown one are shown as they read.
    assert view.when("2026-12-16T09:15:00", "athlete", "deleted_at") == "dt:16.12.2026 09:15"
    assert view.when("2026-12-16T10:00:00", "team_leg", "starts_at") == "16.12.2026 10:00"
    assert view.when("2026-12-16T10:00:00", "no_such_table", "x") == "16.12.2026 10:00"
    assert view.when("2026-12-16T10:00:00") == "16.12.2026 10:00"
    assert view.when("2026-12-16") == "d:16.12.2026"
    assert view.when("2026-12-16 is a day") is None and view.when(5) is None


def test_admin_tabs_are_grouped_and_every_page_marks_its_tab(admin_client: TestClient) -> None:
    """Every admin tab opens, shows its own section and marks itself as the current tab."""
    import re

    from app.core.settings_nav import ADMIN_GROUPS, all_tabs, check, group

    tabs = all_tabs()
    check(tabs)
    known = {key for key, _label, _icon in ADMIN_GROUPS}
    assert all(t.group in known for t in tabs), [t.key for t in tabs if t.group not in known]
    groups = group(tabs)
    assert [g.key for g in groups] == [key for key, _l, _i in ADMIN_GROUPS]
    assert max(len(g.tabs) for g in groups) <= 10  # one row that scrolls
    for g in groups:
        for tab in g.tabs:
            page = admin_client.get(tab.href)
            assert page.status_code == 200, tab.href
            sub = page.text.split("data-admin-tabs", 1)[1].split("</nav>", 1)[0]
            current = re.findall(r'href="([^"]+)" class="subtab subtab-active"', sub)
            assert current == [tab.href], (tab.href, current)
            # Only the tabs of this section are listed under it.
            shown = {x.href for x in (g.tabs if tab in g.more else g.main)}
            if g.more and tab not in g.more:  # the rare pages are one link away
                shown.add(f"/admin#settings-more-{g.key}")
            assert set(re.findall(r'href="([^"]+)"', sub)) == shown
            top = page.text.split("data-admin-groups", 1)[1].split("</nav>", 1)[0]
            assert f'class="tab tab-active" data-admin-group="{g.key}"' in top


def test_permission_matrix_form_answers_with_an_ascii_toast_header(
    admin_client: TestClient, seed: Seed
) -> None:
    """The toast text is Cyrillic; unescaped it cannot be an HTTP header (was a 500)."""
    token = page_csrf(admin_client, "/admin/permissions")
    r = admin_client.post(
        "/admin/permissions",
        data={
            "user_id": seed.coach.id,
            "resource": "sample.item",
            "level": "read",
            "csrf_token": token,
        },
    )
    assert r.status_code == 200
    header = r.headers["HX-Trigger"]
    assert header.isascii()
    assert not json.loads(header)["toast"]["message"].isascii()


def test_club_settings_are_an_item_of_the_user_menu(
    admin_client: TestClient, coach_client: TestClient
) -> None:
    home = admin_client.get("/").text
    club_settings = 'href="/admin" role="menuitem" tabindex="-1" class="nav-link'
    assert club_settings in home and "data-settings-gear" not in home
    assert 'href="/admin" class="nav-link' not in home
    # 2FA is reached from "password and security", not from its own menu item.
    assert 'href="/account/2fa" class="nav-link' not in home
    assert 'href="/account/settings" role="menuitem"' in home
    # The change requests keep their menu entry even when none wait (they are not a page
    # of the settings any more); the counter shows only while some wait.
    entry = home.split('href="/admin/changes" class="nav-link', 1)
    assert len(entry) == 2 and "nav-count" not in entry[1].split("</a>", 1)[0]
    changes = admin_client.get("/admin/changes").text
    assert 'href="/admin/changes" class="nav-link nav-link-active"' in changes
    assert 'data-user-menu-item="club-settings" aria-current' not in changes
    users = admin_client.get("/admin/users").text
    assert 'data-user-menu-item="club-settings" aria-current="page"' in users
    assert 'href="/admin"' not in coach_client.get("/").text


def test_waiting_change_requests_are_counted_on_their_menu_entry(
    admin_client: TestClient, seed: Seed, db: Session
) -> None:
    from tests.api.test_notifications_send_checks import _change_request

    _change_request(db, seed, decide_permission=None)
    home = admin_client.get("/").text
    entry = home.split('href="/admin/changes" class="nav-link', 1)[1].split("</a>", 1)[0]
    assert '<span class="nav-count">1</span>' in entry


def test_role_switch_of_a_module_that_is_off_for_the_club_is_disabled(
    admin_client: TestClient,
) -> None:
    """The attributes used to run together (``checkeddisabled``) and both were lost."""
    from tests.api.test_i18n_coverage import glued_attributes

    body = {"module": "medical", "role": "*", "enabled": False}
    assert admin_client.put("/api/v1/admin/modules", json=body).status_code == 204
    html = admin_client.get("/admin/modules").text
    switch = html.split('data-function-switch="medical:coach"', 1)[1].split(">", 1)[0]
    assert " disabled" in switch
    assert glued_attributes(html) == []


def test_users_are_compact_cards_with_their_position(admin_client: TestClient) -> None:
    """One card per person, name and position; the details open on a tap. No table that
    must be scrolled sideways on a phone."""
    page = admin_client.get("/admin/users").text
    assert (
        "data-users-list" in page
        and "<table" not in page.split("data-users-list", 1)[1].split("</ul>", 1)[0]
    )
    card = page.split('data-user-card="admin"', 1)[1].split("</details>", 1)[0]
    # The owner decided the super-administrator's role is never shown.
    assert "data-user-position" not in card.split("</summary>", 1)[0]
    coach = page.split('data-user-card="coach"', 1)[1].split("</summary>", 1)[0]
    assert "data-user-position>Тренер<" in coach
    assert "Останній вхід" in card and "Відкрити й змінити" in card


def test_the_club_name_leads_home(admin_client: TestClient) -> None:
    page = admin_client.get("/admin/users").text
    assert page.count('<a href="/" class=') >= 2 and page.count("data-home-link") == 2
