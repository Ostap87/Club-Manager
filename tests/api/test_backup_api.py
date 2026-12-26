"""Backups admin API/UI (RBAC, download safety, audit) and the health endpoint."""

from __future__ import annotations

import zipfile
from collections.abc import Iterator
from io import BytesIO

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.config import Settings
from app.core.models import AuditLog, Role
from tests.api.conftest_b import enable_widgets
from tests.conftest import Seed, add_user, page_csrf, web_login

CLUB_ADMIN_PASSWORD = "Club-Admin-Pass-2026!"


@pytest.fixture
def club_admin_client(app: FastAPI, db: Session, seed: Seed) -> Iterator[TestClient]:
    """An admin of the club who is not the super-admin."""
    add_user(db, seed.club, "clubadmin", CLUB_ADMIN_PASSWORD, Role.ADMIN)
    with TestClient(app) as c:
        web_login(c, "clubadmin", CLUB_ADMIN_PASSWORD)
        yield c


def create(client: TestClient) -> str:
    r = client.post("/api/v1/admin/backups")
    assert r.status_code == 201, r.text
    name: str = r.json()["name"]
    return name


def test_healthz_without_auth(client: TestClient) -> None:
    r = client.get("/healthz")
    assert r.status_code == 200
    assert r.json() == {"status": "ok"}


@pytest.mark.sqlite_only("the built-in backups are of SQLite; PostgreSQL has pg_dump")
def test_admin_lists_creates_and_downloads(admin_client: TestClient, db: Session) -> None:
    r = admin_client.get("/api/v1/admin/backups")
    assert r.status_code == 200
    assert r.json()["status"]["level"] == "never"
    assert r.json()["backups"] == []

    name = create(admin_client)

    body = admin_client.get("/api/v1/admin/backups").json()
    assert body["status"]["level"] == "ok"
    assert body["status"]["file"] == name
    assert [b["name"] for b in body["backups"]] == [name]

    for url in (f"/api/v1/admin/backups/{name}/download", f"/admin/backups/{name}/download"):
        d = admin_client.get(url)
        assert d.status_code == 200
        assert d.headers["content-type"] == "application/zip"
        assert name in d.headers["content-disposition"]
        with zipfile.ZipFile(BytesIO(d.content)) as zf:
            assert {"scm.db", "manifest.json"} <= set(zf.namelist())

    events = db.scalars(select(AuditLog.summary).where(AuditLog.action == "backup")).all()
    assert sorted(events) == ["created", "downloaded", "downloaded"]


@pytest.mark.sqlite_only("the built-in backups are of SQLite; PostgreSQL has pg_dump")
def test_admin_backups_page_and_form(admin_client: TestClient) -> None:
    page = admin_client.get("/admin/backups")
    assert page.status_code == 200
    assert 'action="/admin/backups"' in page.text
    # The tab is shown in the "Система" section of the admin area.
    assert 'href="/admin/backups"' in admin_client.get("/admin/modules").text

    token = page_csrf(admin_client, "/admin/backups")
    r = admin_client.post("/admin/backups", data={"csrf_token": token}, follow_redirects=False)
    assert r.status_code == 303
    page = admin_client.get("/admin/backups")
    assert "scm-backup-" in page.text
    assert "/download" in page.text


@pytest.mark.sqlite_only("the built-in backups are of SQLite; PostgreSQL has pg_dump")
def test_a_damaged_database_is_named_to_the_owner(
    admin_client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    from app.core.backup import service

    create(admin_client)
    enable_widgets(admin_client, "last_backup")
    monkeypatch.setattr(service, "_is_whole", lambda _conn: False)
    token = page_csrf(admin_client, "/admin/backups")
    r = admin_client.post("/admin/backups", data={"csrf_token": token})
    assert "Копію не створено: базу даних пошкоджено" in r.text
    assert "data-backup-database-damaged" in r.text
    assert "відновити дані з останньої справної копії" in r.text
    assert "integrity check" not in r.text  # the technical words stay in the file
    assert "Базу даних пошкоджено" in admin_client.get("/").text


def test_dashboard_widget_for_admin(admin_client: TestClient, coach_client: TestClient) -> None:
    # The block itself: "no backup yet" on «Потребує уваги» leads to the same page.
    block = 'aria-labelledby="w-last_backup"'
    assert block not in admin_client.get("/").text  # off by default
    enable_widgets(admin_client, "last_backup")
    html = admin_client.get("/").text
    assert 'href="/admin/backups"' in html[html.index(block) :]
    assert 'href="/admin/backups"' not in coach_client.get("/").text


@pytest.mark.sqlite_only("the built-in backups are of SQLite; PostgreSQL has pg_dump")
def test_backup_widget_confirms_local_archive(admin_client: TestClient, settings: Settings) -> None:
    from app.core.audit.privacy import default_gettext
    from app.core.storage.space import format_size

    enable_widgets(admin_client, "last_backup")
    name = create(admin_client)
    path = settings.backups_dir / name
    page = admin_client.get("/").text
    assert f"backups/{name}" in page and str(settings.data_dir) not in page
    assert format_size(path.stat().st_size, default_gettext()) in page
    path.unlink()
    page = admin_client.get("/").text
    assert name not in page and default_gettext()("dashboard.backup.missing") in page


@pytest.mark.parametrize(
    ("method", "url"),
    [
        ("get", "/api/v1/admin/backups"),
        ("post", "/api/v1/admin/backups"),
        ("get", "/api/v1/admin/backups/scm-backup-20260101-030000.zip/download"),
        ("get", "/admin/backups"),
        ("get", "/admin/backups/scm-backup-20260101-030000.zip/download"),
    ],
)
def test_coach_is_forbidden(coach_client: TestClient, method: str, url: str) -> None:
    r = getattr(coach_client, method)(url)
    assert r.status_code == 403


@pytest.mark.parametrize(
    ("method", "url"),
    [
        ("get", "/api/v1/admin/backups"),
        ("post", "/api/v1/admin/backups"),
        ("get", "/api/v1/admin/backups/scm-backup-20260101-030000.zip/download"),
        ("get", "/admin/backups"),
        ("get", "/admin/backups/scm-backup-20260101-030000.zip/download"),
    ],
)
def test_club_admin_who_is_not_superadmin_is_forbidden(
    club_admin_client: TestClient, method: str, url: str
) -> None:
    r = getattr(club_admin_client, method)(url)
    assert r.status_code == 403


def test_club_admin_sees_no_backup_tab_or_widget(club_admin_client: TestClient) -> None:
    assert club_admin_client.get("/admin/users").status_code == 200
    assert 'href="/admin/backups"' not in club_admin_client.get("/admin/users").text
    assert 'href="/admin/backups"' not in club_admin_client.get("/").text


def test_anonymous_is_rejected(client: TestClient) -> None:
    assert client.get("/api/v1/admin/backups").status_code == 401


@pytest.mark.sqlite_only("the built-in backups are of SQLite; PostgreSQL has pg_dump")
@pytest.mark.parametrize(
    "name",
    [
        "..%2F..%2Fscm.db",
        "..%2Fscm.db",
        "scm.db",
        ".secret_key",
        "status.json",
        "scm-backup-20260101-030000.zip.part",
        "..%5C..%5Cscm.db",
        "scm-backup-29991399-999999.zip",
    ],
)
def test_download_rejects_traversal_and_unknown_files(
    admin_client: TestClient, settings: Settings, name: str
) -> None:
    create(admin_client)
    (settings.backups_dir / "scm-backup-20260101-030000.zip.part").write_bytes(b"x")
    for prefix in ("/api/v1/admin/backups", "/admin/backups"):
        r = admin_client.get(f"{prefix}/{name}/download")
        assert r.status_code == 404, (prefix, name)


def test_download_of_missing_backup_is_404(admin_client: TestClient) -> None:
    r = admin_client.get("/api/v1/admin/backups/scm-backup-20260101-030000.zip/download")
    assert r.status_code == 404
