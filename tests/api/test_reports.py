"""Reports module: permissions, CSV export audit, templates, API run."""

from __future__ import annotations

import re
from datetime import date

from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.i18n import get_translator
from app.core.models import AuditLog
from app.core.reports import csv_safe
from tests.api.conftest_b import club
from tests.api.test_admin import set_level
from tests.api.test_search import _contact_athlete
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


def test_empty_states_and_reset(admin_client: TestClient) -> None:
    assert "data-templates-empty" in admin_client.get("/reports").text
    html = admin_client.get("/reports", params={"ds": "athletes"}).text
    assert 'data-empty="none"' in html and "data-empty-reset" not in html
    assert "Змініть або скиньте фільтри." not in html
    assert "data-filters-reset" not in html
    html = admin_client.get("/reports", params={"ds": "athletes", "f.minor": "yes"}).text
    assert 'data-empty="filtered"' in html and "data-empty-reset" in html
    assert "Скинути фільтри" in html and "data-filters-reset" in html
    assert "Змініть або скиньте фільтри." in html
    _add(admin_client, "Дитина", 10)
    html = admin_client.get("/reports", params={"ds": "athletes"}).text
    assert re.search(r'<div [^>]*role="region"[^>]*data-report-table', html)
    assert "data-empty=" not in html


def _kinds(client: TestClient) -> list[str]:
    html = client.get("/reports").text
    shown = re.findall(r'href="/reports\?k=([a-z]+)" data-report-kind="([a-z]+)"', html)
    assert all(a == b for a, b in shown)
    assert [k for k, _ in shown] == [k["key"] for k in client.get("/api/v1/reports/kinds").json()]
    return [k for k, _ in shown]


def test_start_page_lists_the_ready_reports(admin_client: TestClient) -> None:
    kinds = _kinds(admin_client)
    assert kinds[:4] == ["roster", "contacts", "absent", "memberships"]
    assert {"medical", "insurance", "documents", "belts", "medals", "federations"} <= set(kinds)
    html = admin_client.get("/reports").text
    assert "data-report-own" in html and "data-report-table" not in html
    t = get_translator("uk")
    for kind in admin_client.get("/api/v1/reports/kinds").json():
        page = admin_client.get("/reports", params={"k": kind["key"]})
        assert page.status_code == 200, kind
        assert kind["label"] in page.text and kind["about"] in page.text
        assert kind["columns"] and not t.has(kind["label"])  # translated, not a key
        # What the page shows is what the API runs.
        r = admin_client.post("/api/v1/reports/run", json=kind)
        assert r.status_code == 200, r.text


def test_a_ready_report_opens_with_its_filters_and_keeps_changes(
    admin_client: TestClient,
) -> None:
    _add(admin_client, "Активний", 30)
    _add(admin_client, "Минулий", 30)
    gone = next(
        a["id"]
        for a in admin_client.get("/api/v1/athletes").json()["items"]
        if "Минулий" in a["last_name"]
    )
    r = admin_client.patch(f"/api/v1/athletes/{gone}", json={"status": "left"})
    assert r.status_code == 200, r.text
    html = admin_client.get("/reports", params={"k": "roster"}).text
    assert "Активний" in html and "Минулий" not in html
    # Its own filters first, the rest in one fold; nothing to reset yet.
    assert html.index('name="f.club"') < html.index("data-report-more")
    assert html.index("data-report-more") < html.index('name="f.minor"')
    assert 'name="k" value="roster"' in html and "data-filters-reset" not in html
    # The form sends every field: a filter taken off stays off, the way back is the report.
    html = admin_client.get("/reports", params={"k": "roster", "ds": "athletes", "c": "name"}).text
    assert "Минулий" in html
    assert re.search(r'href="/reports\?k=roster"[^>]*data-filters-reset', html)
    assert admin_client.get("/reports", params={"k": "nope"}).status_code == 404


def test_a_ready_report_needs_the_right_to_what_it_tells(
    admin_client: TestClient, coach_client: TestClient, seed: Seed
) -> None:
    set_level(admin_client, seed, "athlete.core", "read")
    set_level(admin_client, seed, "report", "read")
    for resource in ("athlete.contacts", "membership", "medical", "insurance"):
        set_level(admin_client, seed, resource, "none")
    kinds = _kinds(coach_client)
    assert "roster" in kinds
    assert not {"contacts", "memberships", "medical", "insurance"} & set(kinds)
    for key in ("contacts", "memberships"):
        assert coach_client.get("/reports", params={"k": key}).status_code == 404
        file = coach_client.get("/reports/export.csv", params={"k": key})
        assert file.status_code in (403, 404)
    set_level(admin_client, seed, "report", "none")
    assert coach_client.get("/reports").status_code in (403, 404)
    assert coach_client.get("/api/v1/reports/kinds").status_code in (403, 404)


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


def _report_finds(client: TestClient, q: str, aid: str) -> tuple[bool, bool]:
    """Whether the athlete is found by ``q`` in the builder page and in the API run."""
    html = client.get("/reports", params={"ds": "athletes", "f.q": q}).text
    r = client.post(
        "/api/v1/reports/run",
        json={"dataset": "athletes", "filters": {"q": q}, "columns": ["last_name"]},
    )
    assert r.status_code == 200, r.text
    return f"/athletes/{aid}" in html, [row["cells"] for row in r.json()["rows"]] == [["Ковальчук"]]


def test_search_filter_matches_contacts_only_for_their_readers(
    admin_client: TestClient, coach_client: TestClient, seed: Seed
) -> None:
    aid = _contact_athlete(admin_client, club(admin_client, "Контакти", [seed.coach.id]))
    contacts = ("+380 67 123", "067 123 45", "irina.k@exam")
    for q in (*contacts, "ковальчук"):
        assert _report_finds(admin_client, q, aid) == (True, True), q
    set_level(admin_client, seed, "athlete.core", "read")
    set_level(admin_client, seed, "report", "read")
    set_level(admin_client, seed, "athlete.contacts", "none")
    assert _report_finds(coach_client, "ковальчук", aid) == (True, True)
    for q in contacts:
        assert _report_finds(coach_client, q, aid) == (False, False), q
    set_level(admin_client, seed, "athlete.contacts", "read")
    for q in contacts:
        assert _report_finds(coach_client, q, aid) == (True, True), q


def test_csv_safe_neutralises_formulas() -> None:
    assert csv_safe("=HYPERLINK(1)") == "'=HYPERLINK(1)"
    assert csv_safe("+380671234567").startswith("+")
    assert csv_safe("-5") == "-5"
    assert csv_safe("@cmd") == "'@cmd"
