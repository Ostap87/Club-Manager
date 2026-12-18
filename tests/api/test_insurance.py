"""Insurance: policies CRUD, statuses, scans, permissions, registration warning, pages."""

from __future__ import annotations

import io
from datetime import timedelta

from fastapi.testclient import TestClient
from PIL import Image

from tests.api.conftest_b import enable_widgets
from tests.api.test_admin import set_level
from tests.api.test_athletes import ADULT
from tests.api.test_competitions import _tournament
from tests.api.test_member_clubs import _club
from tests.conftest import Seed, club_day, page_csrf

TODAY = club_day()


def _d(days: int) -> str:
    return (TODAY + timedelta(days=days)).isoformat()


def _png() -> bytes:
    buf = io.BytesIO()
    Image.new("RGB", (40, 30), (10, 120, 200)).save(buf, "PNG")
    return buf.getvalue()


PDF = b"%PDF-1.4\n1 0 obj<<>>endobj\ntrailer<<>>\n%%EOF\n"


def _athlete(client: TestClient, **over: str) -> dict:
    r = client.post("/api/v1/athletes", json={**ADULT, **over})
    assert r.status_code == 201, r.text
    return r.json()


def _policy(client: TestClient, athlete_id: str, **over: str) -> dict:
    body = {"provider": "ARX", "policy_number": "A-1", "valid_from": _d(-10), **over}
    body.setdefault("valid_until", _d(200))
    r = client.post(f"/api/v1/athletes/{athlete_id}/insurance", json=body)
    assert r.status_code == 201, r.text
    return r.json()


def test_crud_statuses_and_validation(admin_client: TestClient) -> None:
    a = _athlete(admin_client)
    url = f"/api/v1/athletes/{a['id']}/insurance"
    p = _policy(admin_client, a["id"])
    assert p["status"] == "valid" and p["has_scan"] is False
    assert _policy(admin_client, a["id"], valid_until=_d(10))["status"] == "expiring"
    assert _policy(admin_client, a["id"], valid_from=_d(-90), valid_until=_d(-1))["status"] == (
        "expired"
    )
    assert _policy(admin_client, a["id"], valid_from=_d(5), valid_until=_d(100))["status"] == (
        "upcoming"
    )

    bad = {"provider": "X", "valid_from": _d(10), "valid_until": _d(1)}
    assert admin_client.post(url, json=bad).status_code == 422
    assert admin_client.post(url, json={"provider": "X"}).status_code == 422
    assert admin_client.post(url, json={"provider": "X", "bogus": 1}).status_code == 422

    r = admin_client.patch(f"{url}/{p['id']}", json={"policy_number": "B-2"})
    assert r.status_code == 200, r.text
    assert r.json()["policy_number"] == "B-2"
    assert admin_client.delete(f"{url}/{p['id']}").status_code == 204
    assert p["id"] not in {x["id"] for x in admin_client.get(url).json()}


def test_tournament_policy_defaults_and_registration_warning(admin_client: TestClient) -> None:
    a = _athlete(admin_client)
    t = _tournament(admin_client, starts_on=_d(20), ends_on=_d(21))
    r = admin_client.post(
        f"/api/v1/athletes/{a['id']}/registrations", json={"tournament_id": t["id"]}
    )
    assert r.status_code == 201, r.text
    regs = f"/api/v1/tournaments/{t['id']}/registrations"
    assert admin_client.get(regs).json()[0]["warnings"] == ["insurance.warning.missing"]

    r = admin_client.post(
        f"/api/v1/athletes/{a['id']}/insurance",
        json={"provider": "Event cover", "tournament_id": t["id"]},
    )
    assert r.status_code == 201, r.text
    p = r.json()
    assert (p["valid_from"], p["valid_until"]) == (_d(20), _d(21))
    assert admin_client.get(regs).json()[0]["warnings"] == []

    # A general policy also covers, a tournament-only one does not count as general status.
    page = admin_client.get(f"/athletes/{a['id']}")
    assert page.status_code == 200
    assert "Event cover" in page.text


def test_general_policy_expiring_before_event_warns(admin_client: TestClient) -> None:
    a = _athlete(admin_client)
    t = _tournament(admin_client, starts_on=_d(40))
    admin_client.post(f"/api/v1/athletes/{a['id']}/registrations", json={"tournament_id": t["id"]})
    _policy(admin_client, a["id"], valid_until=_d(30))
    regs = admin_client.get(f"/api/v1/tournaments/{t['id']}/registrations").json()
    assert regs[0]["warnings"] == ["insurance.warning.missing"]
    _policy(admin_client, a["id"], valid_until=_d(60))
    regs = admin_client.get(f"/api/v1/tournaments/{t['id']}/registrations").json()
    assert regs[0]["warnings"] == []


def test_scan_upload_and_download(admin_client: TestClient) -> None:
    a = _athlete(admin_client)
    p = _policy(admin_client, a["id"])
    url = f"/api/v1/athletes/{a['id']}/insurance/{p['id']}/scan"
    assert admin_client.get(url).status_code == 404

    r = admin_client.put(url, files={"file": ("scan.pdf", PDF, "application/pdf")})
    assert r.status_code == 200, r.text
    assert r.json()["has_scan"] is True
    got = admin_client.get(url)
    assert got.status_code == 200 and got.content.startswith(b"%PDF")

    r = admin_client.put(url, files={"file": ("scan.png", _png(), "image/png")})
    assert r.status_code == 200, r.text
    assert admin_client.get(f"/athletes/{a['id']}/insurance/{p['id']}/scan").status_code == 200

    bad = admin_client.put(url, files={"file": ("x.exe", b"MZ\x90\x00junk", "image/png")})
    assert bad.status_code == 422


def test_web_create_with_scan(admin_client: TestClient) -> None:
    a = _athlete(admin_client)
    token = page_csrf(admin_client, f"/athletes/{a['id']}")
    r = admin_client.post(
        f"/athletes/{a['id']}/insurance",
        data={"csrf_token": token, "provider": "Web cover", "valid_until": _d(90)},
        files={"scan": ("s.pdf", PDF, "application/pdf")},
        follow_redirects=False,
    )
    assert r.status_code in (302, 303), r.text[:300]
    policies = admin_client.get(f"/api/v1/athletes/{a['id']}/insurance").json()
    assert [(x["provider"], x["has_scan"]) for x in policies] == [("Web cover", True)]

    r = admin_client.post(
        f"/athletes/{a['id']}/insurance/{policies[0]['id']}/scan",
        data={"csrf_token": token},
        follow_redirects=False,
    )
    assert r.status_code in (302, 303)


def test_coach_permissions(admin_client: TestClient, coach_client: TestClient, seed: Seed) -> None:
    club = _club(admin_client, "Home", [seed.coach.id])
    a = _athlete(admin_client, member_club=club)
    url = f"/api/v1/athletes/{a['id']}/insurance"
    body = {"provider": "Coach cover", "valid_until": _d(100)}

    assert coach_client.get(url).status_code == 403
    assert coach_client.get("/insurance").status_code == 403

    set_level(admin_client, seed, "athlete.insurance", "propose")
    r = coach_client.post(url, json=body)
    assert r.status_code == 202, r.text
    assert admin_client.get(url).json() == []
    ok = admin_client.post(f"/api/v1/changes/{r.json()['change_id']}/approve", json={})
    assert ok.status_code == 200, ok.text
    pid = admin_client.get(url).json()[0]["id"]
    scan = coach_client.put(f"{url}/{pid}/scan", files={"file": ("s.pdf", PDF, "application/pdf")})
    assert scan.status_code == 403

    set_level(admin_client, seed, "athlete.insurance", "write")
    assert coach_client.post(url, json=body).status_code == 201
    scan = coach_client.put(f"{url}/{pid}/scan", files={"file": ("s.pdf", PDF, "application/pdf")})
    assert scan.status_code == 200, scan.text
    assert coach_client.delete(f"{url}/{pid}").status_code == 403


def test_report_filter_and_columns(admin_client: TestClient) -> None:
    insured = _athlete(admin_client)
    _athlete(admin_client, first_name="Безстраховий", phone="+380671112233")
    _policy(admin_client, insured["id"], policy_number="P-77")
    r = admin_client.get(
        "/reports/export.csv",
        params={
            "ds": "athletes",
            "f.insurance": "uninsured",
            "c": ["first_name", "insurance_status", "insurance_until", "insurance_policy"],
        },
    )
    assert r.status_code == 200, r.text
    lines = r.text.strip().splitlines()
    assert len(lines) == 2 and "Безстраховий" in lines[1], lines

    r = admin_client.get(
        "/reports/export.csv",
        params={"ds": "athletes", "f.insurance": "insured", "c": ["insurance_policy"]},
    )
    lines = r.text.strip().splitlines()
    assert len(lines) == 2 and "P-77" in lines[1], lines


def test_pages_render(admin_client: TestClient) -> None:
    a = _athlete(admin_client)
    _athlete(admin_client, first_name="Другий", phone="+380671112244")
    _policy(admin_client, a["id"], valid_until=_d(5))
    enable_widgets(admin_client, "insurance_expiry")
    for path in (
        "/insurance",
        "/insurance?status=expiring",
        "/insurance?status=none",
        "/insurance?status=bogus",
        f"/athletes/{a['id']}",
        "/",
    ):
        r = admin_client.get(path)
        assert r.status_code == 200, (path, r.text[:500])
        assert "insurance." not in r.text, path  # no untranslated keys
    assert "ARX" in admin_client.get("/").text
    assert "Другий" in admin_client.get("/insurance?status=none").text


def test_page_layout_and_empty_actions(
    admin_client: TestClient, coach_client: TestClient, seed: Seed
) -> None:
    html = admin_client.get("/insurance").text
    assert 'href="/athletes/new" data-empty-actions' in html  # nobody yet: add someone
    a = _athlete(admin_client)
    _policy(admin_client, a["id"])
    html = admin_client.get("/insurance").text
    assert 'role="region"' in html and 'class="avatar"' in html
    # On a phone the table fits: the date moves under the status, no column to scroll to.
    assert "data-valid-phone" in html and "data-scroll-hint" not in html
    html = admin_client.get("/insurance?status=expired").text
    assert 'href="/insurance" data-empty-actions' in html and "Показати всіх (1)" in html
    assert "/athletes/new" not in html

    # The button follows the right to add athletes.
    set_level(admin_client, seed, "athlete.insurance", "read")
    assert set_level(admin_client, seed, "athlete.core", "write") == 204
    assert 'href="/athletes/new" data-empty-actions' in coach_client.get("/insurance").text
    assert set_level(admin_client, seed, "athlete.core", "read") == 204
    assert "data-empty-actions" not in coach_client.get("/insurance").text
