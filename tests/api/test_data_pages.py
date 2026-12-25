"""The data pages share one skeleton, and the confirm dialogs of the other settings pages
name their buttons (settings.md 4.6, 4.7; criteria 72-76)."""

from __future__ import annotations

import re
from pathlib import Path

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

from app.core.models import Role, User
from tests.api.test_admin_rights import RIGHTS, _signed_in, _staff
from tests.api.test_trash import _athlete
from tests.conftest import Seed, add_user, page_csrf, web_login

ROOT = Path(__file__).resolve().parents[2]
PASSWORD = "Club-Admin-Pass-2026!"


def _between(html: str, start: str, end: str) -> str:
    i = html.index(start)
    return html[i : html.index(end, i)]


@pytest.mark.sqlite_only("the built-in backups are of SQLite; PostgreSQL has pg_dump")
def test_backups_follow_the_skeleton(
    app: FastAPI, admin_client: TestClient, db: Session, seed: Seed
) -> None:
    html = admin_client.get("/admin/backups").text
    # The primary action stands in the page header; the empty list offers it again.
    head = _between(html, 'class="page-head-actions', "</div>")
    assert 'action="/admin/backups"' in head and "btn-primary" in head
    empty = _between(html, "data-backup-empty", "</form>")
    assert "Резервних копій ще немає." in empty and "Створити копію зараз" in empty
    assert "<svg" in empty
    assert 'class="card overflow-hidden p-0" data-backup-list' in html and "Збережені копії" in html
    assert 'class="card mb-4" aria-labelledby="backup-status"' in html
    # The note with the server command is the last hint of the page.
    tail = html[html.index("data-backup-list") :]
    assert 'class="field-hint mt-4 max-w-3xl"' in tail and "python -m app.cli" in tail

    token = page_csrf(admin_client, "/admin/backups")
    r = admin_client.post("/admin/backups", data={"csrf_token": token}, follow_redirects=False)
    assert r.status_code == 303
    html = admin_client.get("/admin/backups").text
    assert "data-backup-empty" not in html and '<th scope="col">Дата</th>' in html

    add_user(db, seed.club, "clubadmin", PASSWORD, Role.ADMIN)
    with TestClient(app) as other:
        web_login(other, "clubadmin", PASSWORD)
        assert other.get("/admin/backups").status_code == 403


def test_trash_rows_stack_on_a_phone_and_restore_still_works(admin_client: TestClient) -> None:
    empty = admin_client.get("/admin/trash").text
    assert re.search(r"data-trash-empty><svg[^>]*>.*?</svg><p>", empty, re.S)

    gone = _athlete(admin_client, "Стосовий")
    assert admin_client.delete(f"/api/v1/athletes/{gone}").status_code == 204
    html = admin_client.get("/admin/trash").text
    nav = re.search(r'<nav class="([^"]*)"[^>]*data-trash-kinds>(.*?)</nav>', html, re.S)
    assert nav is not None
    assert {"flex-nowrap", "overflow-x-auto", "md:flex-wrap"} <= set(nav.group(1).split())
    kinds = nav.group(2)
    assert kinds.count("pill shrink-0") >= 2
    assert '<thead class="max-md:hidden">' in html
    row = _between(html, '<tr class="max-md:flex', "</tr>")
    assert "max-md:flex-col" in row and "Стосовий" in row
    # Under 768 px the kind and «who» stand beside the record and the date.
    assert 'md:hidden dark:text-ink-400">Спортсмен ·</span>' in row
    assert 'class="md:hidden"> · ' in row

    token = page_csrf(admin_client, "/admin/trash")
    done = admin_client.post(
        f"/admin/trash/athlete/{gone}/restore",
        data={"csrf_token": token},
        follow_redirects=False,
    )
    assert done.status_code == 303
    assert "data-trash-empty" in admin_client.get("/admin/trash").text


def test_exchange_history_is_a_list_card(admin_client: TestClient) -> None:
    html = admin_client.get("/admin/exchange").text
    assert '<section class="card overflow-hidden p-0" aria-labelledby="x-hist">' in html
    empty = _between(html, "data-history-empty", "</div>")
    assert "Імпортів ще не було." in empty and "<svg" in empty


def test_cloud_fields_use_the_shared_controls(admin_client: TestClient) -> None:
    html = admin_client.get("/admin/cloud").text
    assert 'class="input py-1"' not in html
    assert re.search(r'<input type="checkbox"', html) is None
    assert 'class="checkbox" type="checkbox" name="mirror_deletions"' in html
    assert "data-cloud-errors-empty" in html


def test_storage_areas_empty_state_and_no_variable_names(admin_client: TestClient) -> None:
    html = admin_client.get("/admin/storage").text
    assert "data-storage-areas-empty" in html and "Файлів ще немає." in html
    assert "SCM_" not in html
    assert '<section class="card overflow-hidden p-0" aria-labelledby="st-areas">' in html


def test_module_reference_confirms_name_their_buttons() -> None:
    """Settings pages of modules (4.7): «Підтвердити» is only the fallback."""
    templates = [
        "app/modules/profiles/templates/profiles/admin_coaches.html",
        "app/modules/athletes/templates/athletes/member_clubs.html",
        "app/modules/membership/templates/membership/plans.html",
        "app/modules/sport/templates/sport/weight_categories.html",
        "app/modules/cloud/templates/cloud/admin.html",
        "app/modules/notifications/templates/notifications/admin.html",
    ]
    missing = []
    for rel in templates:
        src = (ROOT / rel).read_text(encoding="utf-8")
        tags = re.findall(r"<(?:form|button)\b[^>]*\bdata-confirm=[^>]*>", src)
        assert tags, rel
        missing += [f"{rel}: {t[:80]}" for t in tags if "data-confirm-label=" not in t]
    assert not missing, missing


def test_cloud_cards_hold_their_tables(admin_client: TestClient) -> None:
    """A wide table scrolls inside its card, not the page (390 px: tests/e2e)."""
    html = admin_client.get("/admin/cloud").text
    assert 'class="card mb-4 overflow-hidden p-0" aria-labelledby="c-areas"' in html


def test_an_admin_never_sees_who_the_owner_is_in_the_trash(
    app: FastAPI, admin_client: TestClient, db: Session
) -> None:
    head = db.query(User).filter(User.is_superadmin.is_(True)).one()
    head.display_name = "Ostap Owneryk"
    db.commit()
    _staff(admin_client, db, "deputy", "admin")
    deputy = _signed_in(app, "deputy")
    gone = _athlete(admin_client, "Masked")
    assert admin_client.delete(f"/api/v1/athletes/{gone}").status_code == 204

    assert "Ostap Owneryk" in admin_client.get("/admin/trash").text
    assert admin_client.get("/api/v1/admin/trash").json()["items"][0]["deleted_by"] == (
        "Ostap Owneryk"
    )
    html = deputy.get("/admin/trash").text
    assert "Ostap Owneryk" not in html
    row = _between(html, '<tr class="max-md:flex', "</tr>")
    assert "адміністратор" in row
    api = deputy.get("/api/v1/admin/trash").json()
    assert "Ostap Owneryk" not in str(api)
    assert api["items"][0]["deleted_by"] == "адміністратор"

    # Another administrator who deleted a record is still named.
    admin_client.put(
        RIGHTS, json={"user_id": _id(db, "deputy"), "right": "admin.trash", "level": "write"}
    )
    other = _athlete(admin_client, "ByDeputy")
    assert deputy.delete(f"/api/v1/athletes/{other}").status_code == 204
    assert "Deputy" in deputy.get("/admin/trash").text


def _id(db: Session, username: str) -> str:
    return db.query(User).filter(User.username == username).one().id


def test_purge_buttons_need_the_purge_right(
    app: FastAPI, admin_client: TestClient, db: Session
) -> None:
    deputy_id = _staff(admin_client, db, "deputy", "admin")
    deputy = _signed_in(app, "deputy")
    gone = _athlete(admin_client, "Kept")
    assert admin_client.delete(f"/api/v1/athletes/{gone}").status_code == 204
    assert "data-trash-purge" in admin_client.get("/admin/trash").text

    html = deputy.get("/admin/trash").text
    assert "Kept" in html
    assert "data-trash-purge" not in html  # neither one record nor «Очистити все»
    token = page_csrf(deputy, "/admin/trash")
    r = deputy.post(f"/admin/trash/athlete/{gone}/purge", data={"csrf_token": token})
    assert r.status_code == 403

    admin_client.put(RIGHTS, json={"user_id": deputy_id, "right": "admin.purge", "level": "write"})
    html = deputy.get("/admin/trash").text
    assert "data-trash-purge " in html and "data-trash-purge-all" in html
