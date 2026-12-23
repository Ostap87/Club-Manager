"""Tags: the club's list (administrators), the tags of an athlete by level, the filter of
the list, the bulk action, the trash."""

from __future__ import annotations

from typing import Any

from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.models import AuditLog
from tests.api.conftest_b import athlete, club, disable_module, set_level
from tests.api.test_bulk_actions import _do, _preview
from tests.conftest import Seed, page_csrf

TAGS = "/api/v1/tags"


def _tag(client: TestClient, name: str, **over: Any) -> str:
    r = client.post(TAGS, json={"name": name, **over})
    assert r.status_code == 201, r.text
    return str(r.json()["id"])


def _of(client: TestClient, athlete_id: str) -> list[str]:
    r = client.get(f"/api/v1/athletes/{athlete_id}/tags")
    assert r.status_code == 200, r.text
    return [t["name"] for t in r.json()]


def test_the_list_belongs_to_administrators(
    admin_client: TestClient, coach_client: TestClient, seed: Seed
) -> None:
    tag = _tag(admin_client, "Збірна", color="violet")
    r = admin_client.post(TAGS, json={"name": "  збірна "})
    assert r.status_code == 422 and "name" in r.json()["errors"]
    assert admin_client.post(TAGS, json={"name": "x" * 41}).status_code == 422
    assert admin_client.post(TAGS, json={"name": "Колір", "color": "url(x)"}).status_code == 422
    set_level(admin_client, seed, "athlete.tag", "write")
    assert coach_client.post(TAGS, json={"name": "Моя"}).status_code == 403
    assert coach_client.patch(f"{TAGS}/{tag}", json={"name": "Моя"}).status_code == 403
    assert coach_client.delete(f"{TAGS}/{tag}").status_code == 403
    assert coach_client.get("/admin/tags").status_code == 403
    assert [t["name"] for t in coach_client.get(TAGS).json()] == ["Збірна"]
    set_level(admin_client, seed, "athlete.tag", "none")
    assert coach_client.get(TAGS).status_code == 403


def test_the_settings_page(admin_client: TestClient) -> None:
    page = admin_client.get("/admin/tags").text
    assert "Міток у клубі ще немає" in page
    token = page_csrf(admin_client, "/admin/tags")
    r = admin_client.post("/admin/tags", data={"csrf_token": token, "name": ""})
    assert r.status_code == 422 and "Вкажіть назву мітки" in r.text
    r = admin_client.post(
        "/admin/tags", data={"csrf_token": token, "name": "Новачок", "color": "emerald"}
    )
    assert r.status_code == 200 and "Новачок" in r.text
    tag = admin_client.get(TAGS).json()[0]
    assert tag["is_active"] and tag["color"] == "emerald"
    admin_client.post(
        f"/admin/tags/{tag['id']}", data={"csrf_token": token, "name": "Нові", "color": "sky"}
    )
    tag = admin_client.get(TAGS).json()[0]
    assert tag["name"] == "Нові" and not tag["is_active"]


def test_the_tags_of_an_athlete_follow_the_level(
    admin_client: TestClient, coach_client: TestClient, seed: Seed, db: Session
) -> None:
    home = club(admin_client, "Мітки", [seed.coach.id])
    a = athlete(admin_client, "Мічений", home)
    stranger = athlete(admin_client, "Чужий", club(admin_client, "Не мій"))
    one, two = _tag(admin_client, "Один"), _tag(admin_client, "Два")
    url = f"/api/v1/athletes/{a}/tags"

    # Without the cards of athletes there are no tags of theirs either.
    set_level(admin_client, seed, "athlete.core", "none")
    set_level(admin_client, seed, "athlete.tag", "write")
    assert coach_client.get(url).status_code == 403
    assert coach_client.delete(f"{url}/{one}").status_code == 403
    set_level(admin_client, seed, "athlete.core", "read")
    set_level(admin_client, seed, "athlete.tag", "read")
    assert coach_client.put(f"{url}/{one}").status_code == 403
    assert coach_client.delete(f"{url}/{one}").status_code == 403

    set_level(admin_client, seed, "athlete.tag", "write")
    assert coach_client.put(f"{url}/{one}").status_code == 200
    assert coach_client.put(f"{url}/{one}").status_code == 200  # once is enough
    assert _of(coach_client, a) == ["Один"]
    foreign = f"/api/v1/athletes/{stranger}/tags"
    assert coach_client.get(foreign).status_code == 404
    assert coach_client.put(f"{foreign}/{one}").status_code == 404
    assert coach_client.delete(f"{foreign}/{one}").status_code == 404

    set_level(admin_client, seed, "athlete.tag", "propose")
    r = coach_client.put(f"{url}/{two}")
    assert r.status_code == 202 and _of(coach_client, a) == ["Один"]
    assert coach_client.delete(f"{url}/{one}").status_code == 403
    change = r.json()["change_id"]
    assert admin_client.post(f"/api/v1/changes/{change}/approve", json={}).status_code == 200
    assert _of(admin_client, a) == ["Два", "Один"]
    db.expire_all()
    entries = db.scalars(
        select(AuditLog)
        .where(AuditLog.entity_type == "athlete", AuditLog.entity_id == a)
        .order_by(AuditLog.created_at, AuditLog.id)
    )
    kept = [e.changes["tags"] for e in entries if "tags" in (e.changes or {})]
    assert kept == [[[], ["Один"]], [["Один"], ["Два", "Один"]]]

    page = admin_client.get(f"/athletes/{a}").text
    assert "data-athlete-tags" in page
    assert admin_client.delete(f"{url}/{one}").json()[0]["name"] == "Два"


def test_bulk_tag_and_the_filter_of_the_list(admin_client: TestClient) -> None:
    home = club(admin_client, "Фільтр")
    ids = [athlete(admin_client, f"Мічений{i}", home) for i in range(3)]
    plain = athlete(admin_client, "Немічений", home)
    tag = _tag(admin_client, "Збори")
    admin_client.put(f"/api/v1/athletes/{ids[0]}/tags/{tag}")
    seen = _preview(admin_client, "tag", ids, tag_id=tag)
    assert seen["count"] == 2 and seen["skipped"][0]["reason"] == "tags.bulk.skip.already"
    _do(admin_client, "tag", ids, tag_id=tag)
    assert all(_of(admin_client, i) == ["Збори"] for i in ids)
    page = admin_client.get(f"/athletes?f.tags={tag}").text
    assert "Мічений2" in page and f"/athletes/{plain}" not in page
    # A tag that is off is not offered and not accepted.
    admin_client.patch(f"{TAGS}/{tag}", json={"is_active": False})
    assert _preview(admin_client, "tag", [plain], 422, tag_id=tag)


def test_a_deleted_tag_comes_back_with_its_athletes(admin_client: TestClient) -> None:
    a = athlete(admin_client, "Повернений", club(admin_client, "Кошик"))
    tag = _tag(admin_client, "Тимчасова")
    admin_client.put(f"/api/v1/athletes/{a}/tags/{tag}")
    assert admin_client.delete(f"{TAGS}/{tag}").status_code == 204
    assert _of(admin_client, a) == []
    token = page_csrf(admin_client, "/admin/trash")
    r = admin_client.post(f"/admin/trash/athlete_tag/{tag}/restore", data={"csrf_token": token})
    assert r.status_code == 200, r.text
    assert _of(admin_client, a) == ["Тимчасова"]
    # Not beside a new tag with the same name.
    admin_client.delete(f"{TAGS}/{tag}")
    _tag(admin_client, "тимчасова")
    r = admin_client.post(f"/admin/trash/athlete_tag/{tag}/restore", data={"csrf_token": token})
    assert "Мітка з такою назвою вже є" in r.text
    assert len(admin_client.get(TAGS).json()) == 1


def test_switched_off(admin_client: TestClient) -> None:
    a = athlete(admin_client, "Вимкнений", club(admin_client, "Вимкнений"))
    disable_module(admin_client, "tags")
    assert admin_client.get(TAGS).status_code == 404
    assert 'id="tags"' not in admin_client.get(f"/athletes/{a}").text
    assert _preview(admin_client, "tag", [a], 404, tag_id="x")
