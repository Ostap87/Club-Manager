"""Restrictions (injuries): records on the profile, "back in training", flags on the
attendance sheet and in the team picker, the dashboard block, permissions."""

from __future__ import annotations

from datetime import date, timedelta

from fastapi.testclient import TestClient

from tests.api.conftest_b import athlete, club, disable_module
from tests.api.test_admin import set_level
from tests.conftest import Seed, page_csrf

TODAY = date.today()


def _d(days: int) -> str:
    return (TODAY + timedelta(days=days)).isoformat()


def _add(client: TestClient, athlete_id: str, **over: object) -> dict:
    body = {"title": "Розтягнення коліна", "level": "no_training", "until": _d(10), **over}
    r = client.post(f"/api/v1/athletes/{athlete_id}/restrictions", json=body)
    assert r.status_code == 201, r.text
    return dict(r.json())


def test_add_edit_and_close(admin_client: TestClient) -> None:
    a = athlete(admin_client, "Травменко", club(admin_client, "Північ"))
    r = _add(admin_client, a)
    assert r["active"] is True and r["since"] == TODAY.isoformat() and r["level"] == "no_training"
    # The profile: a badge in the header and the section on the health tab.
    html = admin_client.get(f"/athletes/{a}").text
    assert "Не тренується до" in html and "data-restriction-active" in html
    assert 'id="restrictions"' in html.split('data-tab-panel="health"')[1]
    # Edit: now trains with limits.
    url = f"/api/v1/athletes/{a}/restrictions/{r['id']}"
    edited = admin_client.patch(url, json={"level": "limited", "note": "без спарингів"})
    assert edited.status_code == 200 and edited.json()["level"] == "limited"
    assert edited.json()["until"] == _d(10)  # untouched fields stay
    # Back in training: the restriction ends today and is no longer active.
    closed = admin_client.post(f"{url}/close")
    assert closed.status_code == 200, closed.text
    assert closed.json()["closed_on"] == TODAY.isoformat() and closed.json()["active"] is False
    html = admin_client.get(f"/athletes/{a}").text
    assert "data-restriction-active" not in html and "Не тренується до" not in html
    assert admin_client.get("/api/v1/restrictions/active").json() == []


def test_active_only_within_its_dates(admin_client: TestClient) -> None:
    home = club(admin_client, "Північ")
    past = athlete(admin_client, "Минулий", home)
    future = athlete(admin_client, "Майбутній", home)
    open_end = athlete(admin_client, "Безстроковий", home)
    assert _add(admin_client, past, since=_d(-20), until=_d(-1))["active"] is False
    assert _add(admin_client, future, since=_d(2), until=_d(9))["active"] is False
    assert _add(admin_client, open_end, since=_d(-3), until=None, level="limited")["active"] is True
    active = admin_client.get("/api/v1/restrictions/active").json()
    assert [r["athlete_name"].split()[0] for r in active] == ["Безстроковий"]


def test_validation(admin_client: TestClient) -> None:
    a = athlete(admin_client, "Травменко", club(admin_client, "Північ"))
    url = f"/api/v1/athletes/{a}/restrictions"

    def errors(**body: object) -> dict[str, str]:
        r = admin_client.post(url, json=body)
        assert r.status_code == 422, r.text
        data = r.json()
        return dict(data.get("errors") or data["detail"]["errors"])

    assert errors(level="limited") == {"title": "athletes.error.required"}
    assert errors(title="x", level="bogus") == {"level": "athletes.error.choice"}
    assert errors(title="x", since=_d(0), until=_d(-1)) == {
        "until": "restrictions.error.until_before_since"
    }


def test_flags_on_attendance_sheet_and_team_picker(admin_client: TestClient) -> None:
    home = club(admin_client, "Північ")
    hurt = athlete(admin_client, "Травменко", home)
    athlete(admin_client, "Здоровенко", home)
    _add(admin_client, hurt, until=_d(5))
    sheet = admin_client.get("/attendance", params={"club": home}).text
    assert sheet.count("data-athlete-flag") == 1
    row = sheet.split('font-medium">Травменко')[1].split("</label>")[0]
    assert "Не тренується до" in row and "Розтягнення коліна" in row
    # The team picker warns too, and the roster row keeps the warning after adding.
    t = admin_client.post(
        "/api/v1/teams", json={"name": "Кубок", "member_club_id": home, "starts_on": _d(20)}
    )
    assert t.status_code == 201, t.text
    team_id = t.json()["id"]
    page = admin_client.get(f"/teams/{team_id}").text
    assert page.count("data-athlete-flag") == 1
    assert "data-athlete-flag" in page.split(f'data-candidate="{hurt}"')[1].split("</li>")[0]
    token = page_csrf(admin_client, f"/teams/{team_id}")
    r = admin_client.post(
        f"/teams/{team_id}/members", data={"athlete_ids": hurt, "csrf_token": token}
    )
    assert r.status_code in (200, 303)
    page = admin_client.get(f"/teams/{team_id}").text
    assert "data-athlete-flag" in page.split('data-member="')[1].split("</tr>")[0]


def test_coach_permissions_and_scope(
    admin_client: TestClient, coach_client: TestClient, seed: Seed
) -> None:
    mine = club(admin_client, "Мій клуб", [seed.coach.id])
    other = club(admin_client, "Чужий клуб")
    own = athlete(admin_client, "Свій", mine)
    foreign = athlete(admin_client, "Чужий", other)
    r = _add(admin_client, own)
    _add(admin_client, foreign)
    body = {"user_id": seed.coach.id, "preset": "none"}
    assert admin_client.post("/api/v1/admin/permissions/preset", json=body).status_code == 200
    assert set_level(admin_client, seed, "athlete.core", "read") == 204
    assert set_level(admin_client, seed, "attendance", "write") == 204
    # No access to restrictions: no section, no badge, no flag, no API.
    html = coach_client.get(f"/athletes/{own}").text
    assert 'id="restrictions"' not in html and "Не тренується" not in html
    assert "data-athlete-flag" not in coach_client.get("/attendance", params={"club": mine}).text
    assert coach_client.get("/api/v1/restrictions/active").status_code == 403
    assert coach_client.get(f"/api/v1/athletes/{own}/restrictions").status_code == 403
    # Read: sees them for own athletes only, cannot change.
    assert set_level(admin_client, seed, "athlete.restriction", "read") == 204
    assert "data-athlete-flag" in coach_client.get("/attendance", params={"club": mine}).text
    active = coach_client.get("/api/v1/restrictions/active").json()
    assert [x["athlete_id"] for x in active] == [own]
    assert coach_client.get(f"/api/v1/athletes/{foreign}/restrictions").status_code == 404
    url = f"/api/v1/athletes/{own}/restrictions/{r['id']}"
    assert coach_client.post(f"{url}/close").status_code == 403
    assert (
        coach_client.post(f"/api/v1/athletes/{own}/restrictions", json={"title": "x"}).status_code
        == 403
    )
    # Propose: the change waits for the administrator.
    assert set_level(admin_client, seed, "athlete.restriction", "propose") == 204
    proposed = coach_client.post(f"{url}/close")
    assert proposed.status_code == 202 and proposed.json()["proposed"] == ["closed_on"]
    assert coach_client.get("/api/v1/restrictions/active").json()[0]["active"] is True
    # Write: direct; delete stays admin-only.
    assert set_level(admin_client, seed, "athlete.restriction", "write") == 204
    assert coach_client.post(f"{url}/close").status_code == 200
    assert coach_client.delete(url).status_code == 403
    assert admin_client.delete(url).status_code == 204


def test_dashboard_block_only_when_somebody_is_restricted(admin_client: TestClient) -> None:
    assert "w-restrictions_active" not in admin_client.get("/").text
    a = athlete(admin_client, "Травменко", club(admin_client, "Північ"))
    _add(admin_client, a)
    home = admin_client.get("/").text
    assert "w-restrictions_active" in home and "Травменко" in home


def test_module_switched_off(admin_client: TestClient) -> None:
    home = club(admin_client, "Північ")
    a = athlete(admin_client, "Травменко", home)
    _add(admin_client, a)
    disable_module(admin_client, "restrictions")
    assert admin_client.get(f"/api/v1/athletes/{a}/restrictions").status_code == 404
    html = admin_client.get(f"/athletes/{a}").text
    assert 'id="restrictions"' not in html and "Не тренується" not in html
    assert "data-athlete-flag" not in admin_client.get("/attendance", params={"club": home}).text
    assert "w-restrictions_active" not in admin_client.get("/").text
