"""«Мої фільтри»: a person's own sets of a list, without what was typed about somebody."""

from __future__ import annotations

import threading

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.models import UserPref
from app.core.saved_filters import LISTS, MAX_SETS, kept
from tests.api.conftest_b import athlete, club, set_level
from tests.conftest import ADMIN_PASSWORD, Seed, page_csrf, web_login


def _send(client: TestClient, url: str, **data: str) -> str:
    data["csrf_token"] = page_csrf(client, "/athletes")
    r = client.post(url, data=data, follow_redirects=False)
    assert r.status_code == 303, r.text
    return r.headers["location"]


def test_a_set_is_kept_opened_and_let_go(
    admin_client: TestClient, coach_client: TestClient, db: Session, seed: Seed
) -> None:
    page = admin_client.get("/athletes?status=active").text
    assert 'action="/filters/athletes"' in page and "Мої фільтри" not in page
    assert 'action="/filters/athletes"' not in admin_client.get("/athletes?q=а").text
    query = "q=таємний&status=active&f.born.min=2010-01-01&f.years.max=17"
    back = _send(admin_client, "/filters/athletes", name="  Діти  клубу ", query=query)
    assert back.startswith("/athletes?") and "q=" in back
    value = db.scalar(select(UserPref.value).where(UserPref.key == "filters.athletes"))
    assert value == [{"name": "Діти клубу", "query": "f.years.max=17&status=active"}]
    page = admin_client.get("/athletes?status=active&f.years.max=17").text
    assert "Мої фільтри" in page and 'action="/filters/athletes/remove"' in page
    # The same set in the other look of the list.
    page = admin_client.get("/athletes?status=active&f.years.max=17&view=table").text
    assert 'action="/filters/athletes/remove"' in page
    assert "Діти клубу" not in coach_client.get("/athletes").text  # of one person only

    # The same name replaces the set.
    _send(admin_client, "/filters/athletes", name="діти клубу", query="status=paused")
    db.expire_all()
    value = db.scalar(select(UserPref.value).where(UserPref.key == "filters.athletes"))
    assert value == [{"name": "діти клубу", "query": "status=paused"}]
    _send(admin_client, "/filters/athletes/remove", name="діти клубу", query="status=paused")
    db.expire_all()
    assert db.scalar(select(UserPref.id).where(UserPref.key == "filters.athletes")) is None


def test_a_set_of_what_is_gone_says_so_and_is_let_go(
    admin_client: TestClient, db: Session, seed: Seed
) -> None:
    gone = "f.group=01ARZ3NDEKTSV4RRFFQ69G5FAV&status=active"
    _send(admin_client, "/filters/athletes", name="Група А", query=gone)
    page = admin_client.get(f"/athletes?{gone}").text
    assert "data-set-changed" in page and 'action="/filters/athletes/remove"' in page
    assert "data-set-changed" not in admin_client.get("/athletes?status=active").text
    _send(admin_client, "/filters/athletes/remove", name="Група А", query=gone)
    assert "Група А" not in admin_client.get("/athletes").text


def test_two_sets_saved_at_once_are_both_kept(
    app: FastAPI, admin_client: TestClient, db: Session, seed: Seed
) -> None:
    start = threading.Barrier(3, timeout=20)
    answers: list[int] = []

    def keep(name: str) -> None:
        with TestClient(app) as c:
            web_login(c, "admin", ADMIN_PASSWORD)
            data = {"csrf_token": page_csrf(c, "/athletes"), "name": name, "query": "status=active"}
            start.wait()
            r = c.post("/filters/athletes", data=data, follow_redirects=False)
            answers.append(r.status_code)

    workers = [threading.Thread(target=keep, args=(n,)) for n in ("Один", "Два", "Три")]
    for w in workers:
        w.start()
    for w in workers:
        w.join(30)
    assert answers == [303, 303, 303]
    value = db.scalar(select(UserPref.value).where(UserPref.key == "filters.athletes"))
    assert {v["name"] for v in value or []} == {"Один", "Два", "Три"}


def test_only_a_few_and_only_of_a_list(admin_client: TestClient, db: Session, seed: Seed) -> None:
    for n in range(MAX_SETS + 2):
        _send(admin_client, "/filters/athletes", name=f"Набір {n}", query=f"f.years.min={n + 1}")
    assert "Спершу приберіть один із них" in admin_client.get("/athletes").text  # why not
    value = db.scalar(select(UserPref.value).where(UserPref.key == "filters.athletes"))
    assert [v["name"] for v in value or []] == [f"Набір {n}" for n in range(MAX_SETS)]
    for name, query in (("", "status=active"), ("Лише пошук", "q=а&panel=1"), ("Порожньо", "")):
        _send(admin_client, "/filters/medical", name=name, query=query)
    assert db.scalar(select(UserPref.id).where(UserPref.key == "filters.medical")) is None
    # The way back stays in the program whatever was sent.
    back = _send(admin_client, "/filters/medical", name="а", query="//evil.example?x=1&next=//e")
    assert back.startswith("/medical")
    token = page_csrf(admin_client, "/athletes")
    sent = {"csrf_token": token, "name": "а", "query": "a=1"}
    assert admin_client.post("/filters/nothing", data=sent).status_code == 404


@pytest.mark.parametrize("key", LISTS)
def test_every_list_offers_its_sets(admin_client: TestClient, key: str) -> None:
    assert LISTS[key].startswith("/") and kept("b=2&a=1&q=x") == "a=1&b=2"
    assert f'data-panel-cookie="scm_{key}_filters"' in admin_client.get(LISTS[key]).text


def test_certificates_by_name_club_and_page(
    admin_client: TestClient, coach_client: TestClient, seed: Seed
) -> None:
    home = club(admin_client, "Дім", [seed.coach.id])
    away = club(admin_client, "Чужий")
    for n in range(22):
        athlete(admin_client, f"Довідкін{n:02}", home)
    athlete(admin_client, "Ґудзь-Чужа", away)
    first = admin_client.get("/medical?tab=missing").text
    assert first.count("data-medical-row") == 20 and "Знайдено: 23" in first
    found = admin_client.get("/medical?tab=missing&q=гудзь").text
    assert found.count("data-medical-row") == 1 and "Ґудзь-Чужа" in found
    assert admin_client.get(f"/medical?tab=all&club={away}").text.count("data-medical-row") == 1
    # Another club's athlete is not found by a coach, by a filter either.
    set_level(admin_client, seed, "medical", "read")
    for query in ("q=гудзь", f"club={away}", "f.years.min=1"):
        assert "Ґудзь-Чужа" not in coach_client.get(f"/medical?tab=all&{query}").text
