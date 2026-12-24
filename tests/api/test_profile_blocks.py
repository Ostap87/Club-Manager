"""The athlete profile as blocks (spec athlete-list-and-profile 2.6-2.8, 2.11): the
header, block order and open state, summaries, pending marks, the competitions split."""

from __future__ import annotations

import re
from datetime import timedelta

from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

from app.core.models import PermissionGrant, Role
from tests.api.conftest_b import athlete, club, disable_module
from tests.api.test_admin import set_level
from tests.api.test_athletes import EMERGENCY, MINOR
from tests.api.test_membership import _membership, _plan
from tests.conftest import Seed, add_user, club_day, page_csrf, web_login

TODAY = club_day()
SOON = (TODAY + timedelta(days=20)).isoformat()
PAST = (TODAY - timedelta(days=40)).isoformat()
BLOCK = re.compile(r'<(?:details|section) id="([a-z_]+)" class="card block')


def _panel(html: str, tab: str) -> str:
    part = html.split(f'data-tab-panel="{tab}"')[1]
    return re.split(r'data-tab-panel="[a-z]+"', part)[0]


def _block(html: str, key: str) -> str:
    """Opening tag and head of one block (up to its body)."""
    part = html.split(f'id="{key}" class="card block')[1]
    return part.split('class="block-body"')[0]


def _tournament(client: TestClient, starts_on: str = SOON) -> str:
    body = {"name": "Kyiv Open", "starts_on": starts_on, "location": "Kyiv"}
    r = client.post("/api/v1/tournaments", json=body)
    assert r.status_code == 201, r.text
    return str(r.json()["id"])


def test_block_order_and_open_state(admin_client: TestClient) -> None:
    a = athlete(admin_client, "Блоченко", club(admin_client, "Північ"))
    assert admin_client.patch(f"/api/v1/athletes/{a}", json={"notes": "Ліве коліно"}).is_success
    html = admin_client.get(f"/athletes/{a}").text
    overview = BLOCK.findall(_panel(html, "overview"))
    assert overview[:5] == ["personal", "contacts", "emergency", "parents", "coaches"]
    assert overview.index("notes") > overview.index("coaches")
    assert 'id="danger"' in _panel(html, "overview")
    assert BLOCK.findall(_panel(html, "training"))[:3] == ["membership", "attendance", "groups"]
    health = BLOCK.findall(_panel(html, "health"))
    assert health.index("restrictions") < health.index("medical") < health.index("insurance")
    sport = BLOCK.findall(_panel(html, "sport"))
    assert sport == ["federations", "regalia", "achievements", "weight"]
    assert BLOCK.findall(_panel(html, "competitions")) == ["registrations", "teams", "results"]
    assert BLOCK.findall(_panel(html, "history"))[:2] == ["events", "progress"]
    assert BLOCK.findall(_panel(html, "history"))[-1] == "changes"
    # Closed by default: medical, insurance, weight, changes; restrictions with none active.
    for key in ("medical", "insurance", "weight", "changes", "restrictions"):
        assert 'data-block-default="0"' in _block(html, key), key
    assert 'data-block-default="1"' in _block(html, "membership")
    # Fixed blocks are sections without a fold.
    assert html.count('<section id="personal" class="card block') == 1
    assert html.count('<section id="progress" class="card block') == 1
    assert "/static/js/blocks.js" in html


def test_restrictions_open_only_while_active(admin_client: TestClient) -> None:
    a = athlete(admin_client, "Травменко", club(admin_client, "Північ"))
    body = {"title": "Коліно", "level": "no_training", "until": SOON}
    r = admin_client.post(f"/api/v1/athletes/{a}/restrictions", json=body)
    assert r.status_code == 201, r.text
    head = _block(admin_client.get(f"/athletes/{a}").text, "restrictions")
    assert 'data-block-default="1"' in head and " open>" in head
    assert "data-block-summary" in head and "block-attention" in head
    assert "Не тренується до" in head


def test_membership_summary_has_its_status(admin_client: TestClient) -> None:
    a = athlete(admin_client, "Абонентенко", club(admin_client, "Дім"))
    _membership(admin_client, a, _plan(admin_client), start_date=TODAY.isoformat())
    head = _block(admin_client.get(f"/athletes/{a}").text, "membership")
    assert "data-block-summary" in head
    assert re.search(r'<span class="badge badge-[a-z]+', head)


def test_header_has_one_edit_and_no_duplicates(admin_client: TestClient) -> None:
    r = admin_client.post("/api/v1/athletes", json={**MINOR, **EMERGENCY})
    assert r.status_code == 201, r.text
    a = r.json()["id"]
    html = admin_client.get(f"/athletes/{a}").text
    head = html.split("data-profile-head")[1].split("profile-tabs")[0]
    assert head.count(f'href="/athletes/{a}/edit"') == 1
    assert html.count(f'href="/athletes/{a}/edit"') == 1
    assert "у клубі з" not in head and "data-progress-open" not in head
    assert "Друк та експорт" in head
    # A minor without a recorded consent: a badge link to the documents block.
    attention = head.split("data-profile-attention")[1].split("</ul>")[0]
    assert 'href="#documents"' in attention and "badge-warning" in attention
    # The link lands on the real document tiles, first on the health tab.
    health = _panel(html, "health")
    assert BLOCK.findall(health)[0] == "documents"
    tiles = re.findall(r'data-doc-tile="([a-z_]+)" data-doc-status="([a-z]+)"', health)
    assert tiles == [("identity", "missing"), ("sport_passport", "missing"), ("consent", "missing")]
    assert "data-doc-fallback" not in html


def test_tabs_without_blocks_are_hidden_and_disabled_modules_go(
    admin_client: TestClient, coach_client: TestClient, seed: Seed
) -> None:
    north = club(admin_client, "Північ", [seed.coach.id])
    a = athlete(admin_client, "Табенко", north)
    body = {"user_id": seed.coach.id, "preset": "none"}
    assert admin_client.post("/api/v1/admin/permissions/preset", json=body).status_code == 200
    assert set_level(admin_client, seed, "athlete.core", "read") == 204
    assert set_level(admin_client, seed, "athlete.results", "read") == 204
    html = coach_client.get(f"/athletes/{a}").text
    assert 'data-tab="competitions"' in html
    assert 'id="results"' in html and 'id="registrations"' in html
    assert 'id="teams"' not in html and 'id="medical"' not in html
    disable_module(admin_client, "competitions")
    html = coach_client.get(f"/athletes/{a}").text
    assert 'data-tab="competitions"' not in html and 'id="results"' not in html


def test_proposed_records_mark_their_block(
    admin_client: TestClient, coach_client: TestClient, seed: Seed
) -> None:
    a = athlete(admin_client, "Пропоненко", club(admin_client, "Північ", [seed.coach.id]))
    assert set_level(admin_client, seed, "athlete.results", "propose") == 204
    body = {"event_name": "Cup", "event_date": PAST, "place": 2}
    r = coach_client.post(f"/api/v1/athletes/{a}/results", json=body)
    assert r.status_code == 202, r.text
    html = admin_client.get(f"/athletes/{a}").text
    assert "data-block-pending" in _block(html, "results")
    assert "data-block-pending" not in _block(html, "registrations")
    # A registration proposed from the web form goes back to its own block.
    t = _tournament(admin_client)
    token = page_csrf(coach_client, f"/athletes/{a}")
    r = coach_client.post(
        f"/athletes/{a}/registrations",
        data={"csrf_token": token, "tournament_id": t},
        follow_redirects=False,
    )
    assert r.status_code == 303 and r.headers["location"].endswith("#registrations")
    assert "data-block-pending" in _block(admin_client.get(f"/athletes/{a}").text, "registrations")
    # Sport blocks count their proposals too.
    assert set_level(admin_client, seed, "athlete.regalia", "propose") == 204
    title = {"kind": "title", "name": "Champion"}
    r = coach_client.post(f"/api/v1/athletes/{a}/titles", json=title)
    assert r.status_code == 202, r.text
    html = admin_client.get(f"/athletes/{a}").text
    assert "data-block-pending" in _block(html, "achievements")
    assert "data-block-pending" not in _block(html, "regalia")


def test_pending_marks_only_requests_the_viewer_may_see(
    app: FastAPI, db: Session, admin_client: TestClient, coach_client: TestClient, seed: Seed
) -> None:
    other = add_user(db, seed.club, "coach2", "Coach2-Pass-2026!", Role.COACH)
    for resource, level in (("athlete.core", "read"), ("athlete.regalia", "propose")):
        db.add(
            PermissionGrant(club_id=seed.club.id, user_id=other.id, resource=resource, level=level)
        )
    db.commit()
    a = athlete(admin_client, "Rivals", club(admin_client, "North", [seed.coach.id, other.id]))
    assert set_level(admin_client, seed, "athlete.core", "read") == 204
    assert set_level(admin_client, seed, "athlete.regalia", "propose") == 204
    r = coach_client.post(f"/api/v1/athletes/{a}/titles", json={"kind": "title", "name": "Cup"})
    assert r.status_code == 202, r.text
    assert "data-block-pending" in _block(admin_client.get(f"/athletes/{a}").text, "achievements")
    assert "data-block-pending" in _block(coach_client.get(f"/athletes/{a}").text, "achievements")
    with TestClient(app) as c:
        web_login(c, "coach2", "Coach2-Pass-2026!")
        html = c.get(f"/athletes/{a}").text
    assert "data-block-pending" not in _block(html, "achievements")


def test_registrations_summary_skips_withdrawn_and_deleted(admin_client: TestClient) -> None:
    a = athlete(admin_client, "Entrant", club(admin_client, "East"))
    days = {"Gone Cup": 5, "Left Cup": 10, "Kept Cup": 30}
    ids = {}
    for name, d in days.items():
        body = {"name": name, "starts_on": (TODAY + timedelta(days=d)).isoformat()}
        t = admin_client.post("/api/v1/tournaments", json=body)
        assert t.status_code == 201, t.text
        ids[name] = t.json()["id"]
        r = admin_client.post(
            f"/api/v1/athletes/{a}/registrations", json={"tournament_id": ids[name]}
        )
        assert r.status_code == 201, r.text
        ids[name + " reg"] = r.json()["id"]
    r = admin_client.patch(
        f"/api/v1/athletes/{a}/registrations/{ids['Left Cup reg']}",
        json={"tournament_id": ids["Left Cup"], "status": "withdrawn"},
    )
    assert r.status_code == 200, r.text
    assert admin_client.delete(f"/api/v1/tournaments/{ids['Gone Cup']}").status_code == 204
    head = _block(admin_client.get(f"/athletes/{a}").text, "registrations")
    summary = head.split("data-block-summary")[1]
    assert "Kept Cup" in summary
    assert "Left Cup" not in summary and "Gone Cup" not in summary
    assert "1 \u0437\u0430\u044f\u0432\u043a\u0430 " in summary


def test_proposed_field_is_marked_in_place(
    admin_client: TestClient, coach_client: TestClient, seed: Seed
) -> None:
    a = athlete(admin_client, "Полевенко", club(admin_client, "Північ", [seed.coach.id]))
    assert set_level(admin_client, seed, "athlete.core", "propose") == 204
    assert set_level(admin_client, seed, "athlete.contacts", "propose") == 204
    r = coach_client.patch(f"/api/v1/athletes/{a}", json={"phone": "+380671234567"})
    assert r.status_code == 202, r.text
    html = admin_client.get(f"/athletes/{a}").text
    assert html.count('data-field-pending="phone"') == 1
    assert 'data-field-pending="email"' not in html
    assert 'id="pending"' in _panel(html, "overview")
