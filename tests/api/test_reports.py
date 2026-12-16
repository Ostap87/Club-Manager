"""Reports module: permissions, CSV export audit, templates, API run."""

from __future__ import annotations

from datetime import date

from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.models import AuditLog
from app.core.reports import csv_safe
from tests.api.test_admin import set_level
from tests.conftest import Seed, club_day


def _add(client: TestClient, last: str, years: int) -> None:
    today = club_day()
    body = {
        "last_name": last,
        "first_name": "Тест",
        "birth_date": date(today.year - years, 1, 1).isoformat(),
        "emergency_name": "Батько",
        "emergency_phone": "0671234567",
    }
    assert client.post("/api/v1/athletes", json=body).status_code == 201


def test_admin_builder_filters_and_exports(admin_client: TestClient, db: Session) -> None:
    _add(admin_client, "Дорослий", 30)
    _add(admin_client, "Дитина", 10)
    r = admin_client.get("/reports", params={"ds": "athletes", "f.minor": "yes"})
    assert r.status_code == 200
    assert "Дитина" in r.text and "Дорослий" not in r.text

    r = admin_client.get(
        "/reports/export.csv", params={"ds": "athletes", "c": ["last_name", "age"]}
    )
    assert r.status_code == 200
    assert r.headers["content-type"].startswith("text/csv")
    text = r.content.decode("utf-8-sig")
    assert text.splitlines()[0].count(";") == 1
    assert "Дорослий" in text
    exports = db.scalars(
        select(AuditLog).where(AuditLog.action == "export", AuditLog.entity_type == "report")
    ).all()
    assert len(exports) == 1


def test_coach_read_level_can_view_but_not_export_or_save(
    admin_client: TestClient, coach_client: TestClient, seed: Seed
) -> None:
    assert coach_client.get("/reports").status_code in (403, 404)
    set_level(admin_client, seed, "athlete.core", "read")
    set_level(admin_client, seed, "report", "read")
    assert coach_client.get("/reports").status_code == 200
    assert coach_client.get("/reports/export.csv", params={"ds": "athletes"}).status_code == 403
    body = {"name": "X", "dataset": "athletes"}
    assert coach_client.post("/api/v1/reports/templates", json=body).status_code == 403

    set_level(admin_client, seed, "report", "write")
    assert coach_client.get("/reports/export.csv", params={"ds": "athletes"}).status_code == 200
    assert coach_client.post("/api/v1/reports/templates", json=body).status_code == 201


def test_contact_columns_hidden_without_contacts_permission(
    admin_client: TestClient, coach_client: TestClient, seed: Seed
) -> None:
    set_level(admin_client, seed, "athlete.core", "read")
    set_level(admin_client, seed, "report", "read")
    cols = {c["key"] for c in coach_client.get("/api/v1/reports/datasets").json()[0]["columns"]}
    assert "phone" not in cols
    set_level(admin_client, seed, "athlete.contacts", "read")
    cols = {c["key"] for c in coach_client.get("/api/v1/reports/datasets").json()[0]["columns"]}
    assert "phone" in cols


def test_templates_overwrite_and_admin_delete(
    admin_client: TestClient, coach_client: TestClient, seed: Seed
) -> None:
    body = {"name": "Заявка", "dataset": "athletes", "filters": {"minor": "yes"}}
    first = admin_client.post("/api/v1/reports/templates", json=body).json()
    second = admin_client.post(
        "/api/v1/reports/templates", json={**body, "columns": ["last_name"]}
    ).json()
    assert first["id"] == second["id"]
    assert second["definition"]["columns"] == ["last_name"]
    assert len(admin_client.get("/api/v1/reports/templates").json()) == 1

    set_level(admin_client, seed, "athlete.core", "read")
    set_level(admin_client, seed, "report", "write")
    assert coach_client.delete(f"/api/v1/reports/templates/{first['id']}").status_code == 403
    assert admin_client.delete(f"/api/v1/reports/templates/{first['id']}").status_code == 204
    assert admin_client.get("/api/v1/reports/templates").json() == []


def test_api_run(admin_client: TestClient) -> None:
    _add(admin_client, "Дорослий", 30)
    _add(admin_client, "Дитина", 10)
    r = admin_client.post(
        "/api/v1/reports/run",
        json={"dataset": "athletes", "filters": {"minor": "no"}, "columns": ["last_name"]},
    )
    assert r.status_code == 200, r.text
    data = r.json()
    assert data["total"] == 1
    assert data["rows"][0]["cells"] == ["Дорослий"]


def test_csv_safe_neutralises_formulas() -> None:
    assert csv_safe("=HYPERLINK(1)") == "'=HYPERLINK(1)"
    assert csv_safe("+380671234567").startswith("+")
    assert csv_safe("-5") == "-5"
    assert csv_safe("@cmd") == "'@cmd"
