"""«Права тренерів» on any width (settings.md 4.4): the table of every coach and the list
of one coach, the legend, the never-delete row, empty states and a cell's answer."""

from __future__ import annotations

import json
import re

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.core.admin.permissions import PermissionMatrixService
from app.core.db import utcnow
from app.core.models import AuditLog, PermissionGrant, Role, UserClub
from tests.api.conftest_b import set_level
from tests.conftest import ADMIN_PASSWORD, Seed, add_user, page_csrf, web_login

PAGE = "/admin/permissions"


def _signed_in(app: FastAPI, username: str, password: str = ADMIN_PASSWORD) -> TestClient:
    c = TestClient(app)
    web_login(c, username, password)
    return c


def _options(html: str, select_id: str) -> list[str]:
    match = re.search(rf'<select[^>]*id="{select_id}".*?</select>', html, re.S)
    assert match, f"no select {select_id}"
    return re.findall(r'<option value="([a-z]+)"', match.group(0))


def test_both_views_by_default(admin_client: TestClient, seed: Seed) -> None:
    html = admin_client.get(PAGE).text
    assert "data-matrix" in html
    # The list of the first coach, hidden from 1024 px where the table is shown.
    assert f'data-coach-list="{seed.coach.id}"' in html
    assert re.search(r'class="matrix-list lg:hidden"', html)
    assert re.search(r'class="matrix-wrap hidden lg:block', html)
    # Every view switch is hidden under 768 px.
    for nav in re.findall(r'<nav class="segmented ([^"]*)"[^>]*data-view-switch', html):
        assert nav.startswith("hidden ")
    # Both views carry the never-delete row; ids of the two views never clash.
    assert html.count("data-delete-row") == 2
    ids = re.findall(r'<select[^>]*id="(lv-[^"]+)"', html)
    assert len(ids) == len(set(ids))
    assert f"lv-t-{seed.coach.id}-sample-item" in ids
    assert f"lv-l-{seed.coach.id}-sample-item" in ids


def test_view_all_shows_the_table_from_768(admin_client: TestClient) -> None:
    html = admin_client.get(PAGE, params={"view": "all"}).text
    assert 'class="matrix-wrap hidden md:block' in html
    assert 'class="matrix-list md:hidden"' in html
    assert re.search(r'href="/admin/permissions\?view=all"[^>]*aria-current="page"', html)


def test_one_coach_list(admin_client: TestClient, seed: Seed) -> None:
    r = admin_client.get(PAGE, params={"coach": seed.coach.id})
    assert r.status_code == 200
    html = r.text
    assert "data-matrix" not in html
    assert 'class="matrix-list "' in html
    assert re.search(rf'<option value="{seed.coach.id}" selected>', html)
    assert "data-coach-group" in html and 'data-coach-row="sample.item"' in html
    assert "Секрет" not in html
    # Each select is named for its resource and its coach.
    assert re.search(r'aria-label="Тестові записи: рівень доступу для [^"]+"', html)
    assert "data-delete-row" in html and "Лише адміністратори" in html


def test_one_role_list(admin_client: TestClient) -> None:
    r = admin_client.get(PAGE, params={"coach": "role:assistant"})
    assert r.status_code == 200
    assert 'data-coach-list="role:assistant"' in r.text
    assert 'id="lv-l-assistant-sample-item"' in r.text


@pytest.mark.parametrize("coach", ["nobody", "role:bogus", "role:admin"])
def test_unknown_coach_is_404(admin_client: TestClient, coach: str) -> None:
    assert admin_client.get(PAGE, params={"coach": coach}).status_code == 404


def test_an_admin_is_no_coach_here(admin_client: TestClient, seed: Seed) -> None:
    assert admin_client.get(PAGE, params={"coach": seed.admin.id}).status_code == 404


def test_the_owner_is_never_listed_to_another_admin(
    app: FastAPI, admin_client: TestClient, db: Session, seed: Seed
) -> None:
    # Only one super-administrator may exist: the seeded admin hands the title to a coach.
    seed.admin.is_superadmin = False
    db.flush()
    owner = add_user(db, seed.club, "owner", ADMIN_PASSWORD, Role.COACH, superadmin=True)
    add_user(db, seed.club, "deputy", ADMIN_PASSWORD, Role.ADMIN)
    db.commit()
    assert owner.id in _signed_in(app, "owner").get(PAGE).text  # he sees himself
    assert owner.id not in admin_client.get(PAGE).text
    deputy = _signed_in(app, "deputy")
    html = deputy.get(PAGE).text
    assert seed.coach.id in html
    assert owner.id not in html and "Owner" not in html
    assert deputy.get(PAGE, params={"coach": owner.id}).status_code == 404


def test_read_only_resource_offers_only_read(admin_client: TestClient, seed: Seed) -> None:
    html = admin_client.get(PAGE, params={"coach": seed.coach.id}).text
    ids = re.findall(r'<select[^>]*id="(lv-l-[^"]+)"', html)
    assert ids
    # No resource without "propose" offers it; levels stay none/read/propose/write.
    assert "propose" not in _options(html, f"lv-l-{seed.coach.id}-sample-flag")
    for select_id in ids:
        assert set(_options(html, select_id)) <= {"none", "read", "propose", "write"}


def test_list_cell_change_keeps_its_id_and_is_audited(
    admin_client: TestClient, db: Session, seed: Seed
) -> None:
    token = page_csrf(admin_client, PAGE)
    form = {"user_id": seed.coach.id, "resource": "sample.item", "csrf_token": token}
    r = admin_client.post(PAGE, data={**form, "level": "read", "at": "l"})
    assert r.status_code == 200, r.text
    assert f'id="lv-l-{seed.coach.id}-sample-item"' in r.text
    assert 'hx-disabled-elt="this"' in r.text
    assert f"рівень доступу для {seed.coach.display_name}" in r.text
    assert json.loads(r.headers["HX-Trigger"])["toast"]["message"] == "Права оновлено."
    audits = db.scalar(
        select(func.count()).select_from(AuditLog).where(AuditLog.entity_type == "permission_grant")
    )
    assert audits == 1
    # An unknown place falls back to the table's.
    r = admin_client.post(PAGE, data={**form, "level": "write", "at": "x"})
    assert f'id="lv-t-{seed.coach.id}-sample-item"' in r.text


def test_propose_where_unsupported_changes_nothing(
    admin_client: TestClient, db: Session, seed: Seed
) -> None:
    token = page_csrf(admin_client, PAGE)
    form = {"user_id": seed.coach.id, "resource": "sample.flag", "csrf_token": token, "at": "l"}
    r = admin_client.post(PAGE, data={**form, "level": "propose"})
    assert r.status_code == 422
    assert "toast" in r.headers.get("HX-Trigger", "")
    stored = db.scalar(
        select(PermissionGrant).where(
            PermissionGrant.user_id == seed.coach.id, PermissionGrant.resource == "sample.flag"
        )
    )
    assert stored is None


def test_reset_from_the_list_comes_back_to_the_coach(admin_client: TestClient, seed: Seed) -> None:
    token = page_csrf(admin_client, PAGE)
    form = {"user_id": seed.coach.id, "csrf_token": token}
    admin_client.post(PAGE, data={**form, "resource": "sample.item", "level": "read"})
    r = admin_client.post(f"{PAGE}/reset", data={**form, "at": "l"}, follow_redirects=False)
    assert r.status_code == 303
    assert r.headers["location"] == f"{PAGE}?coach={seed.coach.id}"
    r = admin_client.post(f"{PAGE}/reset", data=form, follow_redirects=False)
    assert r.headers["location"] == PAGE


@pytest.mark.parametrize("change", ["unknown", "admin", "deleted"])
def test_refused_reset_from_the_list_returns_to_the_page(
    admin_client: TestClient, db: Session, seed: Seed, change: str
) -> None:
    token = page_csrf(admin_client, PAGE)
    user_id = "nobody" if change == "unknown" else seed.coach.id
    if change == "admin":
        membership = db.get(UserClub, (seed.coach.id, seed.club.id))
        assert membership is not None
        membership.role = Role.ADMIN.value
    elif change == "deleted":
        seed.coach.deleted_at = utcnow()
    db.commit()
    form = {"user_id": user_id, "csrf_token": token, "at": "l"}
    r = admin_client.post(f"{PAGE}/reset", data=form, follow_redirects=False)
    assert r.status_code == 303
    assert r.headers["location"] == PAGE


def test_a_deleted_coach_is_left_alone(admin_client: TestClient, db: Session, seed: Seed) -> None:
    token = page_csrf(admin_client, PAGE)
    assert set_level(admin_client, seed, "sample.item", "read") == 204
    seed.coach.deleted_at = utcnow()
    db.commit()
    api = "/api/v1/admin/permissions"
    assert set_level(admin_client, seed, "sample.item", "write") == 422
    assert admin_client.delete(f"{api}/{seed.coach.id}/sample.item").status_code == 422
    assert admin_client.post(f"{api}/{seed.coach.id}/reset").status_code == 422
    form = {"user_id": seed.coach.id, "resource": "sample.item", "csrf_token": token}
    assert admin_client.post(PAGE, data={**form, "level": "write"}).status_code == 422
    assert admin_client.post(f"{PAGE}/clear", data=form).status_code == 422
    db.expire_all()
    stored = db.scalar(
        select(PermissionGrant).where(
            PermissionGrant.user_id == seed.coach.id, PermissionGrant.resource == "sample.item"
        )
    )
    assert stored is not None and stored.level == "read"


def test_legend_folds_on_the_phone(admin_client: TestClient) -> None:
    html = admin_client.get(PAGE).text
    assert re.search(r"<details[^>]*data-legend-fold", html)
    assert "Що означають рівні доступу" in html
    assert "data-never-delete" in html and "Тренер не може видаляти" in html
    # The propose hint is in one copy of the legend only: its id stays unique.
    assert html.count('data-legend-level="propose"') == 2


def test_no_coaches_empty_state(
    app: FastAPI, admin_client: TestClient, db: Session, seed: Seed
) -> None:
    seed.coach.deleted_at = utcnow()
    db.commit()
    html = admin_client.get(PAGE).text
    assert 'data-empty="coaches"' in html
    assert 'href="/admin/users"' in html
    # The role defaults stay to be set, in both views.
    assert "data-matrix" in html and 'data-coach-list="role:head_coach"' in html


def test_no_resources_empty_state(
    admin_client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(PermissionMatrixService, "rows", lambda self: [])
    html = admin_client.get(PAGE).text
    assert 'data-empty="resources"' in html
    assert 'href="/admin/modules"' in html
    assert "data-matrix" not in html and "data-coach-list" not in html


def test_read_only_admin_sees_levels_without_selects(
    app: FastAPI, admin_client: TestClient, db: Session, seed: Seed
) -> None:
    deputy = add_user(db, seed.club, "deputy", ADMIN_PASSWORD, Role.ADMIN)
    db.commit()
    body = {"user_id": deputy.id, "right": "admin.permissions", "level": "read"}
    assert admin_client.put("/api/v1/admin/admin-rights", json=body).status_code == 200
    html = _signed_in(app, "deputy").get(PAGE, params={"coach": seed.coach.id}).text
    assert 'data-coach-row="sample.item"' in html
    assert '<select name="level"' not in html
    assert 'action="/admin/permissions/reset"' not in html
