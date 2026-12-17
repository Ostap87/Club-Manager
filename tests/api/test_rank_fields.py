"""Rank awards: the federation-dependent discipline and rank fields (HTMX fragment and
server checks), and the level / achievements blocks of the profile."""

from __future__ import annotations

from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

from app.core.db import utcnow
from app.modules.athletes.models import Discipline
from tests.api.test_admin import set_level
from tests.api.test_athletes import ADULT
from tests.api.test_member_clubs import _club
from tests.api.test_regalia import _discipline, _rank
from tests.api.test_sport import _federation
from tests.conftest import Seed


def _fields(client: TestClient, athlete_id: str, **params: str):  # type: ignore[no-untyped-def]
    return client.get(f"/athletes/{athlete_id}/ranks/fields", params=params)


def test_rank_fields_follow_the_federation(admin_client: TestClient) -> None:
    a = admin_client.post("/api/v1/athletes", json=ADULT).json()
    ibjjf = _federation(admin_client, "IBJJF")
    blue, kms = _rank(admin_client, "bjj", "blue"), _rank(admin_client, "sport", "kms")

    r = _fields(admin_client, a["id"], prefix="ra-new")
    assert r.status_code == 200
    assert 'id="ra-new-deps"' in r.text
    assert f'value="{blue}"' in r.text and f'value="{kms}"' in r.text

    r = _fields(admin_client, a["id"], prefix="ra-new", federation_id=ibjjf)
    assert 'hx-swap-oob="true"' in r.text and "Списки оновлено для федерації IBJJF." in r.text
    assert f'value="{blue}"' in r.text and f'value="{kms}"' not in r.text
    assert f'value="{_discipline(admin_client, "grappling")}"' not in r.text

    r = _fields(admin_client, a["id"], prefix="ra-new", federation_id=ibjjf, rank_id=kms)
    assert "Пояс або розряд скинуто: федерація IBJJF має інші рівні." in r.text
    r = _fields(
        admin_client,
        a["id"],
        prefix="ra-new",
        federation_id=ibjjf,
        discipline_id=_discipline(admin_client, "grappling"),
    )
    assert "Дисципліну скинуто: федерація IBJJF її не має." in r.text
    assert _fields(admin_client, a["id"], prefix="RA new").status_code == 400


def test_award_server_checks_the_federation(admin_client: TestClient) -> None:
    a = admin_client.post("/api/v1/athletes", json=ADULT).json()
    url = f"/api/v1/athletes/{a['id']}/ranks"
    ibjjf, uww = _federation(admin_client, "IBJJF"), _federation(admin_client, "UWW")
    grappling = _discipline(admin_client, "grappling")
    kms = _rank(admin_client, "sport", "kms")
    day = "2024-01-01"

    r = admin_client.post(
        url,
        json={
            "rank_id": kms,
            "discipline_id": grappling,
            "federation_id": ibjjf,
            "awarded_on": day,
        },
    )
    assert r.status_code == 422
    assert "rank_id" in r.json()["errors"]
    r = admin_client.post(
        url,
        json={
            "rank_id": kms,
            "discipline_id": _discipline(admin_client, "bjj_gi"),
            "federation_id": uww,
            "awarded_on": day,
        },
    )
    assert r.status_code == 422
    assert "discipline_id" in r.json()["errors"]
    ok = {"rank_id": kms, "discipline_id": grappling, "federation_id": uww, "awarded_on": day}
    assert admin_client.post(url, json=ok).status_code == 201
    blue = {"rank_id": _rank(admin_client, "bjj", "blue"), "federation_id": ibjjf}
    assert admin_client.post(url, json={**blue, "awarded_on": day}).status_code == 201


def test_coach_rank_fields_follow_the_permission_level(
    admin_client: TestClient, coach_client: TestClient, seed: Seed
) -> None:
    club = _club(admin_client, "Home", [seed.coach.id])
    a = admin_client.post("/api/v1/athletes", json={**ADULT, "member_club": club}).json()
    assert set_level(admin_client, seed, "athlete.core", "read") == 204
    assert _fields(coach_client, a["id"], prefix="ra-new").status_code == 403
    set_level(admin_client, seed, "athlete.regalia", "read")
    assert _fields(coach_client, a["id"], prefix="ra-new").status_code == 403
    page = coach_client.get(f"/athletes/{a['id']}").text
    assert 'id="regalia"' in page and 'id="achievements"' in page
    assert "ra-new-deps" not in page
    set_level(admin_client, seed, "athlete.regalia", "propose")
    assert _fields(coach_client, a["id"], prefix="ra-new").status_code == 200
    assert "ra-new-deps" in coach_client.get(f"/athletes/{a['id']}").text


def test_deleted_discipline_stays_on_the_saved_award(admin_client: TestClient, db: Session) -> None:
    a = admin_client.post("/api/v1/athletes", json=ADULT).json()
    url = f"/api/v1/athletes/{a['id']}/ranks"
    uww, grappling = _federation(admin_client, "UWW"), _discipline(admin_client, "grappling")
    body = {
        "rank_id": _rank(admin_client, "sport", "kms"),
        "discipline_id": grappling,
        "federation_id": uww,
        "awarded_on": "2024-01-01",
    }
    rid = admin_client.post(url, json=body).json()["id"]
    row = db.get(Discipline, grappling)
    assert row is not None
    row.deleted_at = utcnow()
    db.commit()

    r = admin_client.patch(f"{url}/{rid}", json={"awarded_by": "Coach"})
    assert r.status_code == 200, r.text
    assert r.json()["discipline_id"] == grappling
    assert f'value="{grappling}" selected' in admin_client.get(f"/athletes/{a['id']}").text
    assert admin_client.post(url, json=body).status_code == 422


def test_level_and_achievements_are_separate_blocks(admin_client: TestClient) -> None:
    a = admin_client.post("/api/v1/athletes", json=ADULT).json()
    page = admin_client.get(f"/athletes/{a['id']}").text
    assert 'id="regalia"' in page and 'id="achievements"' in page
    assert "Пояси та розряди" in page
    assert page.index('id="federations"') < page.index('id="regalia"')
    assert page.index('id="regalia"') < page.index('id="achievements"')

    r = admin_client.post(
        f"/athletes/{a['id']}/titles",
        data={"kind": "title", "name": "Чемпіон"},
        follow_redirects=False,
    )
    assert r.status_code == 303, r.text
    assert r.headers["location"].endswith("#achievements")
