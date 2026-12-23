"""Printable A4 athlete sheet: content from all modules, tournament context, permissions."""

from __future__ import annotations

from datetime import timedelta

from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.models import AuditLog
from tests.api.test_admin import set_level
from tests.api.test_athletes import ADULT
from tests.api.test_competitions import _tournament
from tests.api.test_member_clubs import _club
from tests.api.test_regalia import _rank
from tests.api.test_sport import _federation
from tests.conftest import Seed, club_day

TODAY = club_day()


def _d(days: int) -> str:
    return (TODAY + timedelta(days=days)).isoformat()


def _athlete(client: TestClient, **over: object) -> dict:
    body = {
        **ADULT,
        "patronymic": "Григорович",
        "phone": "0671234567",
        "id_doc_type": "id_card",
        "id_doc_number": "001234567",
        "sport_passport_number": "SP-77",
        **over,
    }
    # One phone for everybody here, so the duplicate warning is answered.
    r = client.post("/api/v1/athletes", json=body, params={"confirm_duplicate": "true"})
    assert r.status_code == 201, r.text
    return r.json()


def test_sheet_combines_modules_and_tournament(admin_client: TestClient) -> None:
    a = _athlete(admin_client)
    aid = a["id"]
    blue = _rank(admin_client, "bjj", "blue")
    r = admin_client.post(
        f"/api/v1/athletes/{aid}/ranks",
        json={"rank_id": blue, "stripes": 2, "awarded_on": "2024-03-01"},
    )
    assert r.status_code == 201, r.text
    fed = _federation(admin_client, "UFBJJ")
    r = admin_client.post(
        f"/api/v1/athletes/{aid}/federations",
        json={
            "federation_id": fed,
            "season": TODAY.year,
            "member_number": "M-42",
            "fee_paid": True,
        },
    )
    assert r.status_code == 201, r.text
    t = _tournament(admin_client, name="Кубок Києва", starts_on=_d(20), ends_on=_d(21))
    r = admin_client.post(
        f"/api/v1/athletes/{aid}/registrations",
        json={"tournament_id": t["id"], "weight_class": "-76 кг", "age_category": "Adult"},
    )
    assert r.status_code == 201, r.text

    html = admin_client.get(f"/athletes/{aid}/sheet").text
    assert "Шевченко Тарас Григорович" in html
    assert "001234567" in html and "SP-77" in html  # identity is printed for the admin
    assert "смужок: 2" in html
    assert "M-42" in html and "Сплачено" in html
    assert "Кубок Києва" not in html  # no tournament context
    assert 'data-sheet-section="insurance"' in html and "Немає" in html

    html = admin_client.get(f"/athletes/{aid}/sheet", params={"tournament": t["id"]}).text
    assert "Кубок Києва" in html and "-76 кг" in html
    assert "Немає страховки на дати турніру" in html

    r = admin_client.post(
        f"/api/v1/athletes/{aid}/insurance",
        json={"provider": "Event cover", "policy_number": "EV-1", "tournament_id": t["id"]},
    )
    assert r.status_code == 201, r.text
    html = admin_client.get(f"/athletes/{aid}/sheet", params={"tournament": t["id"]}).text
    assert "EV-1" in html and "Немає страховки" not in html

    # The tournament page links to the batch sheet of its entrants.
    assert (
        f"/athletes/sheets?ids={aid}&amp;tournament={t['id']}"
        in admin_client.get(f"/tournaments/{t['id']}").text
    )


def test_batch_sheets_keep_order_and_skip_unknown(admin_client: TestClient) -> None:
    first = _athlete(admin_client, last_name="Першийпринт")["id"]
    second = _athlete(admin_client, last_name="Другийпринт")["id"]
    r = admin_client.get("/athletes/sheets", params={"ids": f"{second},nope,{first},{second}"})
    assert r.status_code == 200
    html = r.text
    assert html.count('class="sheet-page"') == 2
    assert html.index("Другийпринт") < html.index("Першийпринт")
    empty = admin_client.get("/athletes/sheets", params={"ids": "nope"})
    assert empty.status_code == 200 and 'class="sheet-page"' not in empty.text


def test_sheet_respects_permissions_and_club_scope(
    admin_client: TestClient, coach_client: TestClient, seed: Seed
) -> None:
    mine = _club(admin_client, "Свій", [seed.coach.id])
    other = _club(admin_client, "Чужий")
    a = _athlete(admin_client, last_name="Свійспортсмен", member_club=mine)["id"]
    b = _athlete(admin_client, last_name="Чужийспортсмен", member_club=other)["id"]

    assert coach_client.get(f"/athletes/{a}/sheet").status_code == 403
    set_level(admin_client, seed, "athlete.core", "read")
    html = coach_client.get(f"/athletes/{a}/sheet").text
    assert "Свійспортсмен" in html
    assert "001234567" not in html  # identity not granted
    assert "0671234567" not in html and "67 123 45 67" not in html  # contacts not granted
    assert 'data-sheet-section="regalia"' not in html  # regalia not granted
    assert coach_client.get(f"/athletes/{b}/sheet").status_code == 404
    html = coach_client.get("/athletes/sheets", params={"ids": f"{a},{b}"}).text
    assert "Свійспортсмен" in html and "Чужийспортсмен" not in html

    set_level(admin_client, seed, "athlete.identity", "read")
    assert "001234567" in coach_client.get(f"/athletes/{a}/sheet").text


def test_profile_print_links_to_sheet_and_print_is_audited(
    admin_client: TestClient, db: Session
) -> None:
    aid = _athlete(admin_client)["id"]
    assert f'href="/athletes/{aid}/sheet"' in admin_client.get(f"/athletes/{aid}").text
    assert admin_client.get(f"/athletes/{aid}/sheet").status_code == 200
    rows = db.scalars(
        select(AuditLog).where(AuditLog.action == "export", AuditLog.entity_type == "athlete")
    ).all()
    assert [(r.entity_id, r.summary) for r in rows] == [(aid, "athlete sheet count=1")]


def test_medical_section_checks_tournament_dates(admin_client: TestClient) -> None:
    aid = _athlete(admin_client)["id"]
    t = _tournament(admin_client, name="Літній кубок", starts_on=_d(40), ends_on=_d(41))
    url = f"/athletes/{aid}/sheet"
    assert "Немає довідки" in admin_client.get(url).text

    def cert(valid_until: str) -> None:
        r = admin_client.post(
            "/api/v1/medical/certificates",
            data={
                "athlete_id": aid,
                "issued_on": TODAY.isoformat(),
                "valid_until": valid_until,
                "issuer": "Диспансер",
            },
        )
        assert r.status_code == 201, r.text

    cert(_d(35))
    html = admin_client.get(url, params={"tournament": t["id"]}).text
    assert "Диспансер" in html and "Довідка закінчується до кінця турніру" in html
    cert(_d(120))
    html = admin_client.get(url, params={"tournament": t["id"]}).text
    assert "Дійсна" in html and "Довідка закінчується до кінця турніру" not in html
