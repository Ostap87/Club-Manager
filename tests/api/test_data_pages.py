"""The data pages share one skeleton, and the confirm dialogs of the other settings pages
name their buttons (settings.md 4.6, 4.7; criteria 72-76)."""

from __future__ import annotations

import re
from pathlib import Path

from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

from app.core.models import Role
from tests.api.test_trash import _athlete
from tests.conftest import Seed, add_user, page_csrf, web_login

ROOT = Path(__file__).resolve().parents[2]
PASSWORD = "Club-Admin-Pass-2026!"


def _between(html: str, start: str, end: str) -> str:
    i = html.index(start)
    return html[i : html.index(end, i)]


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
    assert 'class="card p-0" data-backup-list' in html and "Збережені копії" in html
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
    assert '<section class="card p-0" aria-labelledby="x-hist">' in html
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
    assert '<section class="card p-0" aria-labelledby="st-areas">' in html


def test_module_reference_confirms_name_their_buttons() -> None:
    """Settings pages of modules (4.7): «Підтвердити» is only the fallback."""
    templates = [
        "app/modules/profiles/templates/profiles/admin_coaches.html",
        "app/modules/athletes/templates/athletes/member_clubs.html",
        "app/modules/membership/templates/membership/plans.html",
        "app/modules/sport/templates/sport/weight_categories.html",
    ]
    missing = []
    for rel in templates:
        src = (ROOT / rel).read_text(encoding="utf-8")
        tags = re.findall(r"<(?:form|button)\b[^>]*\bdata-confirm=[^>]*>", src)
        assert tags, rel
        missing += [f"{rel}: {t[:80]}" for t in tags if "data-confirm-label=" not in t]
    assert not missing, missing
