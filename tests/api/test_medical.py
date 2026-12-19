"""Medical module: certificates with scans, status boundaries, coach scope, propose /
approve / reject (with the uploaded scan), report columns, daily check, module toggle."""

from __future__ import annotations

import io
from datetime import date, timedelta
from typing import Any

import pytest
from fastapi.testclient import TestClient
from PIL import Image
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.events.bus import bus
from app.core.models import AuditLog, ChangeRequest
from app.core.storage import current_storage
from app.modules.medical.domain import Status, status_of
from app.modules.medical.events import MedicalCertExpiring
from app.modules.medical.jobs import daily_check
from app.modules.medical.models import MedicalCertificate
from tests.api.conftest_b import athlete, club, disable_module, enable_widgets, nav_hrefs, set_level
from tests.conftest import Seed, club_day

TODAY = club_day()
URL = "/api/v1/medical/certificates"
PDF = b"%PDF-1.4\n1 0 obj<<>>endobj\ntrailer<<>>\n%%EOF\n"


def _png() -> bytes:
    out = io.BytesIO()
    Image.new("RGB", (40, 60), (200, 30, 30)).save(out, "PNG")
    return out.getvalue()


def _cert(
    client: TestClient,
    athlete_id: str,
    valid_until: date,
    *,
    issued_on: date | None = None,
    file: tuple[str, bytes, str] | None = None,
    expect: int = 201,
) -> dict[str, Any]:
    data = {
        "athlete_id": athlete_id,
        "issued_on": (issued_on or min(TODAY, valid_until - timedelta(days=1))).isoformat(),
        "valid_until": valid_until.isoformat(),
        "issuer": "Диспансер (демо)",
    }
    r = client.post(URL, data=data, files={"file": file} if file else None)
    assert r.status_code == expect, r.text
    return dict(r.json())


@pytest.mark.parametrize(
    ("until", "expected"),
    [
        (None, Status.MISSING),
        (TODAY - timedelta(days=1), Status.EXPIRED),
        (TODAY, Status.EXPIRING),
        (TODAY + timedelta(days=30), Status.EXPIRING),
        (TODAY + timedelta(days=31), Status.VALID),
    ],
)
def test_status_boundaries(until: date | None, expected: Status) -> None:
    assert status_of(until, TODAY) == expected


def test_create_with_image_and_pdf(admin_client: TestClient, db: Session) -> None:
    home = club(admin_client, "Дім")
    a1 = athlete(admin_client, "Скан", home)
    c = _cert(admin_client, a1, TODAY + timedelta(days=200), file=("scan.png", _png(), "image/png"))
    assert c["status"] == "valid" and c["has_file"]
    r = admin_client.get(c["file_url"])
    assert r.status_code == 200
    assert r.headers["content-type"] == "image/jpeg"  # re-encoded, metadata stripped
    assert "attachment" not in r.headers.get("content-disposition", "")

    pdf = _cert(
        admin_client, a1, TODAY + timedelta(days=10), file=("cert.pdf", PDF, "application/pdf")
    )
    r = admin_client.get(pdf["file_url"])
    assert r.headers["content-type"] == "application/pdf"
    assert r.content == PDF
    assert "attachment" in r.headers["content-disposition"]

    r = admin_client.post(
        URL,
        data={"athlete_id": a1, "issued_on": TODAY.isoformat(), "valid_until": TODAY.isoformat()},
        files={"file": ("x.txt", b"hello world", "text/plain")},
    )
    assert r.status_code == 422
    assert r.json()["errors"]["file"] == "error.upload.bad_type"

    r = admin_client.post(
        URL,
        data={
            "athlete_id": a1,
            "issued_on": (TODAY + timedelta(days=1)).isoformat(),
            "valid_until": TODAY.isoformat(),
        },
    )
    assert r.json()["errors"]["issued_on"] == "medical.error.future"

    # The longest-valid certificate counts; the other one is history.
    hist = admin_client.get(f"/api/v1/medical/athletes/{a1}").json()
    assert [h["id"] for h in hist] == [c["id"], pdf["id"]]
    audited = db.scalars(
        select(AuditLog.action).where(AuditLog.entity_type == "medical_certificate")
    ).all()
    assert audited.count("create") == 2

    # Replacing the scan removes the old file once committed.
    old_key = db.get(MedicalCertificate, c["id"]).file_key  # type: ignore[union-attr]
    r = admin_client.patch(f"{URL}/{c['id']}", files={"file": ("new.png", _png(), "image/png")})
    assert r.status_code == 200, r.text
    assert old_key and not current_storage().exists(old_key)


def test_tabs(admin_client: TestClient) -> None:
    home = club(admin_client, "Дім")
    _cert(admin_client, athlete(admin_client, "Дійсна", home), TODAY + timedelta(days=90))
    _cert(admin_client, athlete(admin_client, "Скоро", home), TODAY + timedelta(days=30))
    _cert(admin_client, athlete(admin_client, "Учора", home), TODAY - timedelta(days=1))
    athlete(admin_client, "Без", home)

    def names(tab: str) -> set[str]:
        rows = admin_client.get("/api/v1/medical", params={"tab": tab}).json()
        return {r["athlete_name"].split()[0] for r in rows}

    assert names("expiring") == {"Скоро"}
    assert names("expired") == {"Учора"}
    assert names("missing") == {"Без"}
    assert len(names("all")) == 4
    for tab in ("expiring", "expired", "missing", "all"):
        assert admin_client.get("/medical", params={"tab": tab}).status_code == 200


def test_coach_scope_and_rights(
    admin_client: TestClient, coach_client: TestClient, seed: Seed
) -> None:
    north = club(admin_client, "Північ", [seed.coach.id])
    south = club(admin_client, "Південь")
    mine_a = athlete(admin_client, "Свій", north)
    other_a = athlete(admin_client, "Чужий", south)
    mine = _cert(
        admin_client, mine_a, TODAY + timedelta(days=5), file=("s.png", _png(), "image/png")
    )
    other = _cert(
        admin_client, other_a, TODAY + timedelta(days=5), file=("s.png", _png(), "image/png")
    )

    assert coach_client.get("/api/v1/medical").status_code == 403
    set_level(admin_client, seed, "medical", "read")
    rows = coach_client.get("/api/v1/medical").json()
    assert [r["athlete_id"] for r in rows] == [mine_a]
    assert coach_client.get(mine["file_url"]).status_code == 200
    assert coach_client.get(other["file_url"]).status_code == 404
    assert coach_client.get(f"{URL}/{other['id']}").status_code == 404
    assert (
        coach_client.post(
            URL, data={"athlete_id": mine_a, "issued_on": "2026-01-01", "valid_until": "2027-01-01"}
        ).status_code
        == 403
    )

    set_level(admin_client, seed, "medical", "write")
    r = coach_client.post(
        URL, data={"athlete_id": other_a, "issued_on": "2026-01-01", "valid_until": "2027-01-01"}
    )
    assert r.status_code == 422
    assert coach_client.delete(f"{URL}/{mine['id']}").status_code == 403
    assert admin_client.delete(f"{URL}/{mine['id']}").status_code == 204
    assert admin_client.post(f"{URL}/{mine['id']}/restore").json()["deleted"] is False


def test_coach_without_club_sees_nothing(
    admin_client: TestClient, coach_client: TestClient, seed: Seed
) -> None:
    home = club(admin_client, "Дім")
    _cert(admin_client, athlete(admin_client, "Пн", home), TODAY + timedelta(days=5))
    set_level(admin_client, seed, "medical", "write")
    assert coach_client.get("/api/v1/medical").json() == []


def test_propose_approve_and_reject(
    admin_client: TestClient, coach_client: TestClient, seed: Seed, db: Session
) -> None:
    home = club(admin_client, "Дім", [seed.coach.id])
    a1 = athlete(admin_client, "Пн", home)
    set_level(admin_client, seed, "medical", "propose")
    data = {"athlete_id": a1, "issued_on": TODAY.isoformat(), "valid_until": "2099-01-01"}
    r = coach_client.post(URL, data=data, files={"file": ("s.png", _png(), "image/png")})
    assert r.status_code == 202, r.text
    change = r.json()["change_id"]
    assert admin_client.get(f"/api/v1/medical/athletes/{a1}").json() == []
    assert admin_client.get(f"/medical/changes/{change}/file").status_code == 200
    assert coach_client.get(f"/medical/changes/{change}/file").status_code == 403
    r = admin_client.post(f"/api/v1/changes/{change}/approve", json={"note": ""})
    assert r.status_code == 200, r.text
    created = admin_client.get(f"/api/v1/medical/athletes/{a1}").json()
    assert len(created) == 1 and created[0]["has_file"]

    # An update proposal with a new scan, rejected: the scan is removed.
    r = coach_client.patch(
        f"{URL}/{created[0]['id']}",
        data={"issuer": "Інший"},
        files={"file": ("n.png", _png(), "image/png")},
    )
    assert r.status_code == 202, r.text
    cr = admin_client.get(f"/api/v1/changes/{r.json()['change_id']}").json()
    assert cr["entity_type"] == "medical_certificate"
    key = db.get(ChangeRequest, cr["id"]).payload["file_key"]  # type: ignore[union-attr]
    assert current_storage().exists(key)
    r = admin_client.post(f"/api/v1/changes/{cr['id']}/reject", json={"note": ""})
    assert r.status_code == 200, r.text
    assert not current_storage().exists(key)
    assert admin_client.get(f"{URL}/{created[0]['id']}").json()["issuer"] is None


def test_report_columns_filter_and_csv(admin_client: TestClient) -> None:
    home = club(admin_client, "Дім")
    _cert(admin_client, athlete(admin_client, "Дійсна", home), date(2099, 1, 1))
    _cert(admin_client, athlete(admin_client, "Учора", home), TODAY - timedelta(days=1))
    athlete(admin_client, "Без", home)
    body: dict[str, Any] = {
        "dataset": "athletes",
        "filters": {},
        "columns": ["last_name", "medical_status", "medical_valid_until"],
    }
    rows = {
        r["cells"][0]: r["cells"][1:]
        for r in admin_client.post("/api/v1/reports/run", json=body).json()["rows"]
    }
    assert rows["Дійсна"] == ["Дійсна", "01.01.2099"]
    assert rows["Учора"][0] == "Прострочена"
    assert rows["Без"] == ["Немає довідки", ""]
    for status, expected in (("expired", ["Учора"]), ("missing", ["Без"]), ("valid", ["Дійсна"])):
        body["filters"] = {"medical_status": status}
        got = admin_client.post("/api/v1/reports/run", json=body).json()["rows"]
        assert [r["cells"][0] for r in got] == expected, status
    r = admin_client.get(
        "/reports/export.csv",
        params=[("ds", "athletes"), ("c", "last_name"), ("c", "medical_valid_until")],
    )
    assert "Довідка дійсна до" in r.content.decode("utf-8-sig")


def test_daily_check(admin_client: TestClient, db: Session) -> None:
    events: list[MedicalCertExpiring] = []
    bus.subscribe(MedicalCertExpiring, events.append)
    home = club(admin_client, "Дім")
    target = athlete(admin_client, "Тридцять", home)
    _cert(admin_client, target, TODAY + timedelta(days=30))
    _cert(admin_client, athlete(admin_client, "Тридцять один", home), TODAY + timedelta(days=31))
    assert daily_check(db, TODAY) == 1
    assert [(e.athlete_id, e.valid_until) for e in events] == [(target, TODAY + timedelta(days=30))]


def test_web_form_upload_and_profile(admin_client: TestClient) -> None:
    home = club(admin_client, "Дім")
    a1 = athlete(admin_client, "Веб", home)
    assert admin_client.get("/medical/new", params={"athlete": a1}).status_code == 200
    r = admin_client.post(
        "/medical/new",
        data={"athlete_id": a1, "issued_on": TODAY.isoformat(), "valid_until": "2099-01-01"},
        files={"file": ("s.png", _png(), "image/png")},
        follow_redirects=False,
    )
    assert r.status_code in (302, 303), r.text
    detail = admin_client.get(r.headers["location"])
    assert detail.status_code == 200 and "/file" in detail.text
    profile = admin_client.get(f"/athletes/{a1}").text
    assert "sec-medical" in profile


def test_module_disabled(admin_client: TestClient) -> None:
    home = club(admin_client, "Дім")
    a1 = athlete(admin_client, "Пн", home)
    c = _cert(admin_client, a1, TODAY + timedelta(days=3), file=("s.png", _png(), "image/png"))
    enable_widgets(admin_client, "medical_overview")
    html = nav_hrefs(admin_client)
    assert 'href="/medical"' in html and "w-medical_overview" in html

    disable_module(admin_client, "medical")
    assert admin_client.get("/api/v1/medical").status_code == 404
    assert admin_client.get("/medical").status_code == 404
    assert admin_client.get(c["file_url"]).status_code == 404
    html = nav_hrefs(admin_client)
    assert 'href="/medical"' not in html and "w-medical_overview" not in html
    assert "sec-medical" not in admin_client.get(f"/athletes/{a1}").text
    cols = {
        c["key"]
        for ds in admin_client.get("/api/v1/reports/datasets").json()
        for c in ds["columns"]
    }
    assert "medical_status" not in cols


def test_list_and_detail_next_actions(
    admin_client: TestClient, coach_client: TestClient, seed: Seed
) -> None:
    home = club(admin_client, "Дім", [seed.coach.id])
    valid = _cert(admin_client, athlete(admin_client, "Дійсна", home), TODAY + timedelta(days=90))
    _cert(admin_client, athlete(admin_client, "Скоро", home), TODAY + timedelta(days=10))
    html = admin_client.get("/medical", params={"tab": "all"}).text
    # The date is the way to the certificate; the only row button is «+ Довідка» (D20),
    # repeated under the badge on a phone and named for screen readers.
    assert html.count("data-cert-link") == 4  # the column and the phone line, per row
    assert f'href="/medical/{valid["id"]}"' in html and 'data-row-action="open"' not in html
    assert html.count('data-row-action="add"') == 1
    assert html.count('data-row-action-phone="add"') == 1
    assert '<span class="sr-only"> — Скоро' in html
    # An empty tab leads back to everyone (audit ST-5).
    html = admin_client.get("/medical", params={"tab": "expired"}).text
    assert 'href="/medical?tab=all" data-empty-actions' in html and "Показати всіх (2)" in html
    html = admin_client.get("/medical", params={"club": club(admin_client, "Порожній")}).text
    assert "data-empty-actions" in html and "Скинути фільтри" in html
    # A certificate without a scan: an in-card empty state that opens the file picker (ST-6).
    html = admin_client.get(f"/medical/{valid['id']}").text
    assert 'data-empty="scan"' in html and 'for="md-file" data-empty-actions' in html

    set_level(admin_client, seed, "medical", "read")
    html = coach_client.get("/medical", params={"tab": "all"}).text
    assert "data-row-action" not in html and html.count("data-cert-link") == 4
    assert 'data-empty="scan"' in (page := coach_client.get(f"/medical/{valid['id']}").text)
    assert "data-empty-actions" not in page


def test_empty_list_offers_create_only_with_the_right(
    admin_client: TestClient, coach_client: TestClient, seed: Seed
) -> None:
    athlete(admin_client, "Без", club(admin_client, "Дім", [seed.coach.id]))
    html = admin_client.get("/medical").text
    assert 'href="/medical/new" data-empty-actions' in html
    set_level(admin_client, seed, "medical", "read")
    html = coach_client.get("/medical").text
    assert "empty-state" in html and "data-empty-actions" not in html


def test_no_athletes_offers_adding_one_with_the_right(
    admin_client: TestClient, coach_client: TestClient, seed: Seed
) -> None:
    html = admin_client.get("/medical").text
    assert "Ще немає активних спортсменів." in html
    assert 'href="/athletes/new" data-empty-actions' in html
    set_level(admin_client, seed, "medical", "read")
    assert set_level(admin_client, seed, "athlete.core", "read") == 204
    html = coach_client.get("/medical").text
    assert "Ще немає активних спортсменів." in html and "data-empty-actions" not in html


def test_the_edit_form_on_the_detail_page_has_an_error_summary(admin_client: TestClient) -> None:
    a = athlete(admin_client, "Detail", club(admin_client, "Club"))
    c = _cert(admin_client, a, TODAY + timedelta(days=90))
    r = admin_client.post(
        f"/medical/{c['id']}",
        data={"issued_on": TODAY.isoformat(), "valid_until": "", "issuer": "X"},
        files={"file": ("scan.txt", b"not a scan", "text/plain")},
    )
    assert r.status_code == 422
    assert "data-error-summary" in r.text
    assert 'href="#md-valid"' in r.text and 'id="valid_until-error"' in r.text
