"""The search of the top bar: GET /search, its entities and the extension point
(docs/development/design/shell-and-home.md, section 2.4 and criteria 13-27)."""

from __future__ import annotations

import re
from typing import Any

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

from app.core import search
from app.core.context import Actor
from app.core.i18n import get_translator
from app.core.models import Role, User
from app.core.modules.registry import registry
from app.core.rbac.service import PermissionService
from app.core.web.templating import templates
from app.modules.athletes.queries import phone_digits
from tests.api.conftest_b import athlete, club, disable_module
from tests.api.test_admin import set_level
from tests.api.test_competitions import PAST, SOON, _tournament
from tests.api.test_groups import RESPONSIBLE
from tests.api.test_portal import _athlete, _born, _invite, _join
from tests.api.test_profiles import _assign
from tests.conftest import Seed

ITEM = re.compile(r'<a href="([^"]+)" id="quick-search-opt-\d+" role="option"')
SCOPE = re.compile(r'data-search-scope="([a-z_]+)"')
ALL = ["athletes", "clubs", "groups", "coaches", "tournaments", "users", "help"]


def _search(client: TestClient, scope: str, q: str, status: int = 200) -> str:
    r = client.get("/search", params={"scope": scope, "q": q})
    assert r.status_code == status, r.text
    return r.text


def _found(client: TestClient, scope: str, q: str) -> list[str]:
    return ITEM.findall(_search(client, scope, q))


def _scopes(client: TestClient) -> list[str]:
    r = client.get("/")
    keys = [e.key for e in r.context["search_scopes"]]  # type: ignore[attr-defined]
    pills = SCOPE.findall(r.text)
    assert pills == (keys if len(keys) > 1 else [])
    if len(keys) == 1:
        assert f'<input type="hidden" name="scope" value="{keys[0]}">' in r.text
    return keys


def _none(admin: TestClient, seed: Seed) -> None:
    body = {"user_id": seed.coach.id, "preset": "none"}
    assert admin.post("/api/v1/admin/permissions/preset", json=body).status_code == 200


def _contact_athlete(
    admin: TestClient,
    home: str,
    phone: str = "067 123 45 67",
    last: str = "Ковальчук",
    email: str = "irina.k@example.com",
) -> str:
    body = {
        "last_name": last,
        "first_name": "Ірина",
        "birth_date": "2000-01-01",
        "member_club": home,
        "phone": phone,
        "email": email,
    }
    r = admin.post("/api/v1/athletes", json=body)
    assert r.status_code == 201, r.text
    return str(r.json()["id"])


# ---- the dialog and the scopes -----------------------------------------------------------


def test_admin_has_seven_scopes_in_order_and_athletes_by_default(
    admin_client: TestClient,
) -> None:
    html = admin_client.get("/").text
    assert SCOPE.findall(html) == ALL
    assert re.search(r'data-search-scope="athletes"[^>]*checked', html)
    assert html.count('<dialog id="quick-search"') == 1
    assert 'role="combobox"' in html and 'aria-controls="quick-search-list"' in html
    assert 'id="quick-search-status"' in html and 'role="status"' in html
    assert 'aria-keyshortcuts="Control+K Meta+K"' in html
    assert "data-search-retry" in html  # the template of the error


def test_macros_draw_nothing_without_scopes() -> None:
    for call in ('search_trigger("field")', 'search_trigger("icon")', "search_dialog()"):
        template = templates().env.from_string(
            '{% from "core/partials/_search.html" import search_trigger, search_dialog'
            " with context %}{{ " + call + " }}"
        )
        assert template.render(_=get_translator("uk").gettext, search_scopes=[]) == "", call


def test_every_scope_needs_its_permission(
    admin_client: TestClient, coach_client: TestClient, seed: Seed
) -> None:
    home = club(admin_client, "Свій", [seed.coach.id])
    athlete(admin_client, "Таємний", home)
    _tournament(admin_client, name="Таємний кубок")
    body = {"name": "Таємна група", "member_club_id": home, **RESPONSIBLE}
    r = admin_client.post("/api/v1/groups", json=body)
    assert r.status_code == 201, r.text
    _assign(admin_client, seed.coach.id, home)
    _none(admin_client, seed)
    assert _scopes(coach_client) == ["help"]
    for scope in ("athletes", "clubs", "groups", "coaches", "tournaments", "users"):
        html = _search(coach_client, scope, "Таємн", 403)
        assert "data-quick-forbidden" in html and "Таємн" not in html, scope
    for resource in ("athlete.core", "training.group", "coach", "tournament"):
        assert set_level(admin_client, seed, resource, "read") == 204
    assert _scopes(coach_client) == [
        "athletes",
        "clubs",
        "groups",
        "coaches",
        "tournaments",
        "help",
    ]
    assert len(_found(coach_client, "athletes", "таємн")) == 1
    assert len(_found(coach_client, "groups", "таємн")) == 1
    assert len(_found(coach_client, "tournaments", "таємн")) == 1
    # Users stay with the administrator.
    _search(coach_client, "users", seed.coach.username, 403)
    assert _found(admin_client, "users", seed.coach.username) == [f"/admin/users/{seed.coach.id}"]


def test_unknown_scope_is_refused(admin_client: TestClient) -> None:
    assert "data-quick-forbidden" in _search(admin_client, "nothing", "аб", 403)


def test_disabled_module_or_hidden_section_removes_its_scopes(
    admin_client: TestClient, coach_client: TestClient, seed: Seed
) -> None:
    assert set_level(admin_client, seed, "athlete.core", "read") == 204
    assert {"athletes", "clubs"} <= set(_scopes(coach_client))
    r = admin_client.put(
        "/api/v1/admin/interface",
        json={"element": "nav:/athletes", "user_id": "*", "visible": False},
    )
    assert r.status_code in (200, 204), r.text
    assert not {"athletes", "clubs"} & set(_scopes(coach_client))
    _search(coach_client, "athletes", "аб", 403)
    assert {"athletes", "clubs"} <= set(_scopes(admin_client))  # admins see everything
    r = admin_client.put(
        "/api/v1/admin/interface",
        json={"element": "nav:/athletes", "user_id": "*", "visible": True},
    )
    assert r.status_code in (200, 204), r.text
    disable_module(admin_client, "athletes", "coach")
    assert "athletes" not in _scopes(coach_client)
    _search(coach_client, "clubs", "аб", 403)
    assert "athletes" in _scopes(admin_client)
    disable_module(admin_client, "competitions")
    assert "tournaments" not in _scopes(admin_client)
    _search(admin_client, "tournaments", "аб", 403)


def test_cabinet_has_no_staff_search(app: FastAPI, admin_client: TestClient) -> None:
    aid = _athlete(admin_client, "Кабінетний", _born(20))
    cabinet = _join(app, _invite(admin_client, aid, "self")["url"], "cabinet")
    html = cabinet.get("/my").text
    assert "data-quick-search-open" not in html and 'id="quick-search"' not in html
    for scope in ("athletes", "help"):
        r = cabinet.get("/search", params={"scope": scope, "q": "Кабінетний"})
        assert r.status_code in (403, 404) and "Кабінетний" not in r.text, scope


def test_no_scopes_while_the_password_must_change(db: Session, seed: Seed) -> None:
    actor = Actor(seed.coach.id, "coach", seed.club.id, Role.COACH)
    perms = PermissionService(db, actor)
    assert [e.key for e in search.scopes_for(db, actor, perms)] != []
    user = db.get(User, seed.coach.id)
    assert user is not None
    user.must_change_password = True
    db.commit()
    assert search.scopes_for(db, actor, perms) == []


def test_a_new_entity_needs_no_change_in_core(
    admin_client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    def _find(db: Any, ctx: Any, perms: Any, q: str, limit: int) -> search.SearchPage:
        return search.SearchPage([search.SearchRow(title=f"Знахідка {q}", href="/x/1")], 1)

    extra = search.SearchEntity(
        key="extra", label_key="search.help.label", icon="book", search=_find, order=35
    )
    original = registry.extensions

    def extensions(point: str) -> list[tuple[str, Any]]:
        found = list(original(point))
        return [*found, ("athletes", extra)] if point == search.SEARCH_EXTENSION_POINT else found

    monkeypatch.setattr(registry, "extensions", extensions)
    assert _scopes(admin_client)[3] == "extra"
    html = _search(admin_client, "extra", "абв")
    assert ITEM.findall(html) == ["/x/1"] and "Знахідка абв" in html
    disable_module(admin_client, "athletes")
    assert "extra" not in _scopes(admin_client)


# ---- what each entity finds --------------------------------------------------------------


def test_hint_limit_all_and_nothing_found(admin_client: TestClient) -> None:
    north = club(admin_client, "Північ")
    for i in range(10):
        athlete(admin_client, f"Петренко{i:02d}", north)
    short = _search(admin_client, "athletes", "п")
    assert "data-quick-hint" in short and ITEM.findall(short) == []
    html = _search(admin_client, "athletes", "петренко")
    assert len(ITEM.findall(html)) == search.LIMIT
    assert "data-quick-all" in html and 'href="/athletes?q=%D0%BF' in html
    assert "Знайдено 10 результатів" in html
    assert "<html" not in html and "<nav" not in html
    none = _search(admin_client, "athletes", "нематакого")
    assert ITEM.findall(none) == [] and "data-quick-none" in none
    others = re.findall(r'data-search-elsewhere="([a-z]+)"', none)
    assert others == [k for k in ALL if k != "athletes"]


def test_athletes_by_name_parts(admin_client: TestClient) -> None:
    north = club(admin_client, "Північ")
    a1 = athlete(admin_client, "Шевченко", north, first="Тарас")
    a2 = athlete(admin_client, "Шевчук", north, first="Оля")
    athlete(admin_client, "Коваль", north, first="Іван")
    assert _found(admin_client, "athletes", "шевч") == [f"/athletes/{a1}", f"/athletes/{a2}"]
    assert _found(admin_client, "athletes", "оля шев") == [f"/athletes/{a2}"]
    html = _search(admin_client, "athletes", "Шевченко")
    assert "Північ" in html and "quick-item-active" in html


def test_coach_finds_only_own_clubs(
    admin_client: TestClient, coach_client: TestClient, seed: Seed
) -> None:
    mine = club(admin_client, "Мій клуб", [seed.coach.id])
    other = club(admin_client, "Чужий клуб")
    a1 = athlete(admin_client, "Сидоренко", mine)
    athlete(admin_client, "Сидорчук", other)
    for home, name in ((mine, "Сидорова група"), (other, "Сидорів гурт")):
        body = {"name": name, "member_club_id": home, **RESPONSIBLE}
        assert admin_client.post("/api/v1/groups", json=body).status_code == 201
    for resource in ("athlete.core", "training.group"):
        assert set_level(admin_client, seed, resource, "read") == 204
    assert _found(coach_client, "athletes", "сидор") == [f"/athletes/{a1}"]
    assert len(_found(admin_client, "athletes", "сидор")) == 2
    assert _found(coach_client, "clubs", "клуб") == [f"/athletes?club={mine}"]
    assert len(_found(admin_client, "clubs", "клуб")) == 2
    assert len(_found(coach_client, "groups", "сидор")) == 1
    assert len(_found(admin_client, "groups", "сидор")) == 2


def test_contacts_are_matched_only_with_the_right(
    admin_client: TestClient, coach_client: TestClient, seed: Seed
) -> None:
    home = club(admin_client, "Контакти", [seed.coach.id])
    aid = _contact_athlete(admin_client, home)
    me = [f"/athletes/{aid}"]
    queries = ("+380 67 123", "+380671234567", "067 123 45", "67 123 45 67", "(067) 123-45")
    for q in (*queries, "irina.k@exam"):
        assert _found(admin_client, "athletes", q) == me, q
        assert f"/athletes/{aid}" in admin_client.get("/athletes", params={"q": q}).text, q
    assert "Прізвище, ім&#39;я, нік або телефон" in admin_client.get("/").text
    assert set_level(admin_client, seed, "athlete.core", "read") == 204
    assert set_level(admin_client, seed, "athlete.contacts", "none") == 204
    for q in (*queries, "irina.k@exam"):
        assert _found(coach_client, "athletes", q) == [], q
        assert f"/athletes/{aid}" not in coach_client.get("/athletes", params={"q": q}).text, q
    assert _found(coach_client, "athletes", "ковальчук") == me
    html = coach_client.get("/").text
    assert "Прізвище, ім&#39;я або нік" in html and "нік або телефон" not in html


def test_phone_digits() -> None:
    assert phone_digits("+380 67 123") == "38067123"
    assert phone_digits("067 123") == phone_digits("(067)-123") == "38067123"
    assert phone_digits("67 123") == "67123"
    assert phone_digits("06") is None  # the minimum counts what was typed
    assert phone_digits("12") is None
    assert phone_digits("67a") is None


def test_phone_keeps_the_operator_code(admin_client: TestClient) -> None:
    home = club(admin_client, "Оператори")
    kyivstar = _contact_athlete(admin_client, home, "067 123 45 67", "Перший", "a@example.com")
    vodafone = _contact_athlete(admin_client, home, "050 671 23 01", "Другий", "b@example.com")
    for q in ("067 123", "+380 67 123", "38067123"):
        assert _found(admin_client, "athletes", q) == [f"/athletes/{kyivstar}"], q
        html = admin_client.get("/athletes", params={"q": q}).text
        assert f"/athletes/{kyivstar}" in html and f"/athletes/{vodafone}" not in html, q
    assert _found(admin_client, "athletes", "050 671") == [f"/athletes/{vodafone}"]
    # Without a country code or a trunk 0, the digits match anywhere in the number.
    assert len(_found(admin_client, "athletes", "67123")) == 2


def test_groups_coaches_and_tournaments(admin_client: TestClient, seed: Seed) -> None:
    home = club(admin_client, "Схід", [seed.coach.id])
    body = {"name": "Ранкова", "member_club_id": home, "coach_user_id": seed.coach.id}
    r = admin_client.post("/api/v1/groups", json=body)
    assert r.status_code == 201, r.text
    gid = r.json()["id"]
    assert admin_client.patch(f"/api/v1/groups/{gid}", json={"is_active": False}).status_code == 200
    html = _search(admin_client, "groups", "ранк")
    assert ITEM.findall(html) == [f"/schedule/groups/{gid}"]
    assert "Схід" in html and seed.coach.display_name in html and "Неактивна" in html
    _assign(admin_client, seed.coach.id, home)
    name = seed.coach.display_name
    html = _search(admin_client, "coaches", name.split()[0])
    assert ITEM.findall(html) == [f"/coaches/{seed.coach.id}"] and "Схід" in html
    past = _tournament(admin_client, name="Кубок минулий", starts_on=PAST)
    soon = _tournament(admin_client, name="Кубок близький", starts_on=SOON)
    html = _search(admin_client, "tournaments", "кубок")
    assert ITEM.findall(html) == [f"/tournaments/{soon['id']}", f"/tournaments/{past['id']}"]
    assert html.count("Минув") == 1
    assert _found(admin_client, "tournaments", "київ") != []  # by location
