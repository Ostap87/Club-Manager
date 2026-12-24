"""A record restored from the trash has everything it had: a tournament its entries,
results, policies and teams; a thing its issues with the deposits; a training its marks."""

from __future__ import annotations

import re
from datetime import timedelta
from typing import Any

from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

from app.modules.competitions.models import Result
from app.modules.insurance.models import InsurancePolicy
from tests.api.conftest_b import athlete, club, set_level
from tests.api.test_competitions import PAST, _tournament
from tests.api.test_equipment import ISSUES, _give, _return, _thing
from tests.api.test_insurance import _policy
from tests.api.test_teams import _team
from tests.api.test_trash import TRASH, _restore, _trash
from tests.conftest import Seed, club_day, page_csrf


def _with_everything(client: TestClient) -> tuple[dict[str, Any], str, dict[str, str]]:
    t = _tournament(client, starts_on=PAST)
    a = athlete(client, "Турнірний", club(client, "Дім"))
    own = f"/api/v1/athletes/{a}"
    entry = client.post(f"{own}/registrations", json={"tournament_id": t["id"]})
    result = client.post(f"{own}/results", json={"tournament_id": t["id"], "place": 1})
    assert (entry.status_code, result.status_code) == (201, 201), entry.text + result.text
    policy = _policy(client, a, tournament_id=t["id"])
    team = _team(client, None, tournament_id=t["id"])
    return (
        t,
        a,
        {"entry": entry.json()["id"], "result": result.json()["id"]}
        | {
            "policy": policy["id"],
            "team": team["id"],
        },
    )


def _seen(client: TestClient, t: str, a: str, ids: dict[str, str]) -> dict[str, Any]:
    own = f"/api/v1/athletes/{a}"
    return {
        "entries": [
            (r["id"], r["tournament_id"]) for r in client.get(f"{own}/registrations").json()
        ],
        "results": [
            (r["id"], r["tournament_id"], r["place"]) for r in client.get(f"{own}/results").json()
        ],
        "policies": [(p["id"], p["tournament_id"]) for p in client.get(f"{own}/insurance").json()],
        "team": client.get(f"/api/v1/teams/{ids['team']}").json()["tournament_id"],
        "count": client.get(f"/api/v1/tournaments/{t}").json().get("registrations"),
    }


def test_a_tournament_comes_back_with_everything(admin_client: TestClient) -> None:
    t, a, ids = _with_everything(admin_client)
    before = _seen(admin_client, t["id"], a, ids)
    assert before["count"] == 1 and before["team"] == t["id"]
    assert admin_client.delete(f"/api/v1/tournaments/{t['id']}").status_code == 204
    assert admin_client.get(f"/api/v1/tournaments/{t['id']}").status_code == 404
    assert _restore(admin_client, "tournament", t["id"]) == 204
    assert _seen(admin_client, t["id"], a, ids) == before


def test_records_corrected_meanwhile_keep_their_tournament(
    admin_client: TestClient, db: Session
) -> None:
    """The form of a result or a policy names the deleted tournament, so saving another
    field does not lose the link."""
    t, a, ids = _with_everything(admin_client)
    assert admin_client.delete(f"/api/v1/tournaments/{t['id']}").status_code == 204
    page = admin_client.get(f"/athletes/{a}").text
    chosen = f'<option value="{t["id"]}" selected>'
    assert page.count(chosen) >= 2
    token = page_csrf(admin_client, f"/athletes/{a}")
    kept = {"csrf_token": token, "tournament_id": t["id"]}
    r = admin_client.post(
        f"/athletes/{a}/results/{ids['result']}",
        data={**kept, "event_name": "Kyiv Open", "event_date": PAST, "place": "2"},
        follow_redirects=False,
    )
    assert r.status_code == 303, r.text
    r = admin_client.patch(
        f"/api/v1/athletes/{a}/registrations/{ids['entry']}", json={"weight_class": "до 76 кг"}
    )
    assert r.status_code == 200 and r.json()["tournament_id"] == t["id"], r.text
    until = (club_day() + timedelta(days=90)).isoformat()
    r = admin_client.post(
        f"/athletes/{a}/insurance/{ids['policy']}",
        data={**kept, "provider": "Інша компанія", "valid_until": until},
        follow_redirects=False,
    )
    assert r.status_code == 303, r.text
    result, policy = db.get(Result, ids["result"]), db.get(InsurancePolicy, ids["policy"])
    assert result is not None and policy is not None
    db.refresh(result)
    db.refresh(policy)
    assert (result.place, result.tournament_id) == (2, t["id"])
    assert (policy.provider, policy.tournament_id) == ("Інша компанія", t["id"])


def test_a_deleted_tournament_is_not_given_to_a_new_record(admin_client: TestClient) -> None:
    t, _a, _ids = _with_everything(admin_client)
    other = athlete(admin_client, "Інший", None)
    assert admin_client.delete(f"/api/v1/tournaments/{t['id']}").status_code == 204
    body = {"tournament_id": t["id"], "event_name": "X", "event_date": PAST, "place": 1}
    r = admin_client.post(f"/api/v1/athletes/{other}/results", json=body)
    assert r.status_code == 422 and "tournament_id" in r.json()["errors"]


def test_a_thing_comes_back_with_its_issues_and_deposits(admin_client: TestClient) -> None:
    item = _thing(admin_client, "Захист", inventory_number="Z-7")
    a = athlete(admin_client, "Захисний", None)
    issue = _give(admin_client, item, a, deposit="350,50", note="Нове")
    # With an athlete it does not go: the deposit is still to be returned.
    assert admin_client.delete(f"/api/v1/equipment/items/{item}").status_code == 422
    _return(admin_client, issue)
    before = admin_client.get(f"{ISSUES}/{issue}").json()
    assert float(before["deposit"]) == 350.5
    assert admin_client.delete(f"/api/v1/equipment/items/{item}").status_code == 204
    (row,) = _trash(admin_client, "equipment_item")["items"]
    assert "застав" in row["purge_note"]
    assert _restore(admin_client, "equipment_item", item) == 204
    assert admin_client.get(f"{ISSUES}/{issue}").json() == before


def test_a_training_comes_back_with_its_marks(admin_client: TestClient, seed: Seed) -> None:
    home = club(admin_client, "Зал")
    ids = [athlete(admin_client, name, home) for name in ("Перший", "Другий")]
    marks = [
        {"athlete_id": ids[0], "status": "present"},
        {"athlete_id": ids[1], "status": "excused"},
    ]
    body = {"member_club_id": home, "held_on": club_day().isoformat(), "marks": marks}
    url = "/api/v1/attendance/sessions"
    s = admin_client.post(url, json={**body, "note": "Спаринги"}).json()["id"]
    before = admin_client.get(f"{url}/{s}").json()
    assert admin_client.delete(f"{url}/{s}").status_code == 204
    (row,) = _trash(admin_client, "attendance_session")["items"]
    assert "відмітки" in row["purge_note"]
    assert _restore(admin_client, "attendance_session", s) == 204
    assert admin_client.get(f"{url}/{s}").json() == before


def test_the_question_says_what_goes_with_a_tournament(admin_client: TestClient) -> None:
    t = _tournament(admin_client)
    assert admin_client.delete(f"/api/v1/tournaments/{t['id']}").status_code == 204
    assert re.search(r"реєстрації на цей турнір", admin_client.get("/admin/trash").text)
    assert admin_client.get(TRASH).json()["items"][0]["purge_note"]


def test_a_coach_without_tournaments_keeps_the_link_too(
    admin_client: TestClient, coach_client: TestClient, db: Session, seed: Seed
) -> None:
    home = club(admin_client, "Дім", [seed.coach.id])
    a = athlete(admin_client, "Свій", home)
    t = _tournament(admin_client)
    policy = _policy(admin_client, a, tournament_id=t["id"])
    rights = {"athlete.core": "read", "athlete.insurance": "write", "tournament": "none"}
    for resource, level in rights.items():
        assert set_level(admin_client, seed, resource, level) == 204
    page = coach_client.get(f"/athletes/{a}")
    assert page.status_code == 200
    assert f'<option value="{t["id"]}" selected>' in page.text
    token = page_csrf(coach_client, f"/athletes/{a}")
    r = coach_client.post(
        f"/athletes/{a}/insurance/{policy['id']}",
        data={
            "csrf_token": token,
            "tournament_id": t["id"],
            "provider": "Нова компанія",
            "valid_until": policy["valid_until"],
        },
        follow_redirects=False,
    )
    assert r.status_code == 303
    row = db.get(InsurancePolicy, policy["id"])
    assert row is not None
    db.refresh(row)
    assert (row.provider, row.tournament_id) == ("Нова компанія", t["id"])
