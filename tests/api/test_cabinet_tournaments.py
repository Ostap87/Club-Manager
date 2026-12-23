"""«Найближчі турніри» of the personal cabinet: entered first, the own club's, then those
of the clubs the account follows; nothing about participants."""

from __future__ import annotations

from datetime import timedelta
from typing import Any

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

from app.core.db import utcnow
from app.modules.athletes.models import MemberClub
from tests.api.conftest_b import club, disable_module
from tests.api.test_admin import set_level
from tests.api.test_portal import _athlete, _born, _invite, _join
from tests.conftest import Seed, club_day

TODAY = club_day()


class Family:
    def __init__(self, app: FastAPI, admin: TestClient) -> None:
        self.admin = admin
        self.own, self.other = club(admin, "Клуб А"), club(admin, "Клуб Б")
        self.child = _athlete(admin, "Перша", _born(9), self.own)
        self.parent = _join(app, _invite(admin, self.child, "parent")["url"], "mama", "Олена")

    @property
    def api(self) -> str:
        return f"/api/v1/my/athletes/{self.child}/tournaments"

    def add(self, name: str, days: int, member_club: str | None = None, **over: Any) -> str:
        body = {
            "name": name,
            "starts_on": (TODAY + timedelta(days=days)).isoformat(),
            "member_club_id": member_club,
            **over,
        }
        r = self.admin.post("/api/v1/tournaments", json=body)
        assert r.status_code == 201, r.text
        return str(r.json()["id"])

    def enter(self, tournament: str, athlete: str) -> None:
        r = self.admin.post(
            f"/api/v1/athletes/{athlete}/registrations", json={"tournament_id": tournament}
        )
        assert r.status_code == 201, r.text

    def names(self) -> list[str]:
        r = self.parent.get(self.api)
        assert r.status_code == 200, r.text
        return [t["name"] for t in r.json()]


@pytest.fixture
def family(app: FastAPI, admin_client: TestClient) -> Family:
    return Family(app, admin_client)


def test_entered_first_then_own_then_followed(family: Family) -> None:
    family.add("Минулий", -5, family.own)
    family.add("Для всіх", 10)
    family.add("Свій", 5, family.own)
    family.add("Чужий", 3, family.other)
    family.add("Чернетка", 4, family.own, hidden=True)
    late = family.add("Заявлений", 30, family.other, hidden=True)
    family.enter(late, family.child)
    assert family.names() == ["Заявлений", "Свій", "Для всіх"]

    clubs = f"{family.api}/clubs"
    offered = family.parent.get(clubs).json()
    assert [(c["id"], c["followed"]) for c in offered] == [(family.other, False)]
    r = family.parent.put(clubs, json={"club_ids": [family.other, "nothing"]})
    assert r.status_code == 200 and r.json()[0]["followed"]
    assert family.names() == ["Заявлений", "Свій", "Для всіх", "Чужий"]
    html = family.parent.get("/my/tournaments").text
    assert "Чужий" in html and "Чернетка" not in html
    # The card does not know who looks, so the followed clubs are on the page only.
    html = family.parent.get("/my/results").text
    assert "Свій" in html and "Чужий" not in html and "/my/tournaments?a=" in html
    token = {"csrf_token": family.parent.headers["X-CSRF-Token"]}
    r = family.parent.post(f"/my/tournaments?a={family.child}", data=token)
    assert r.status_code == 200 and family.names() == ["Заявлений", "Свій", "Для всіх"]


def test_only_what_everybody_may_know(family: Family) -> None:
    rival = _athlete(family.admin, "Суперник", _born(10), family.own)
    t = family.add("Кубок", 7, family.own, notes="внутрішнє", organizer="Хтось")
    family.enter(t, rival)
    row = family.parent.get(family.api).json()[0]
    assert set(row) == {
        "id",
        "name",
        "starts_on",
        "ends_on",
        "location",
        "registration_deadline",
        "member_club",
        "entered",
        "request",
        "may_ask",
    }
    assert row["entered"] is False
    for path in ("/my/results", "/my/tournaments"):
        html = family.parent.get(path).text
        assert "Кубок" in html and "Суперник" not in html and "внутрішнє" not in html


def test_followed_for_one_child_stays_when_saved_for_the_other(
    app: FastAPI, family: Family, seed: Seed
) -> None:
    second = _athlete(family.admin, "Друга", _born(11), family.other)
    me = family.parent.get("/api/v1/auth/me").json()["id"]
    link = family.admin.post(
        f"/api/v1/athletes/{second}/account/links",
        json={"user_id": me, "relation": "parent"},
    )
    assert link.status_code == 201, link.text
    first = f"{family.api}/clubs"
    other = f"/api/v1/my/athletes/{second}/tournaments/clubs"
    assert family.parent.put(first, json={"club_ids": [family.other]}).status_code == 200
    assert family.parent.put(other, json={"club_ids": []}).status_code == 200
    assert family.parent.get(first).json()[0]["followed"] is True


def test_refusals(app: FastAPI, family: Family) -> None:
    other = _athlete(family.admin, "Чужа", _born(10), family.own)
    stranger = _join(app, _invite(family.admin, other, "parent")["url"], "tato")
    assert stranger.get(family.api).status_code == 404
    assert stranger.get(f"{family.api}/clubs").status_code == 404
    assert stranger.put(f"{family.api}/clubs", json={"club_ids": []}).status_code == 404
    disable_module(family.admin, "competitions")
    assert family.parent.get(family.api).status_code == 404
    assert family.parent.get("/my/tournaments").status_code == 404


def test_a_coach_gives_a_tournament_only_to_an_own_club(
    family: Family, coach_client: TestClient, seed: Seed
) -> None:
    assert set_level(family.admin, seed, "tournament", "write") == 204
    body = {"name": "Кубок", "starts_on": TODAY.isoformat(), "member_club_id": family.other}
    r = coach_client.post("/api/v1/tournaments", json=body)
    assert r.status_code == 422 and "member_club_id" in r.text
    # Another club's tournament keeps its club when the coach changes something else.
    t = family.add("Чужий", 3, family.other)
    r = coach_client.patch(f"/api/v1/tournaments/{t}", json={"location": "Луцьк"})
    assert r.status_code == 200 and r.json()["member_club_id"] == family.other


def test_a_hidden_one_is_shown_by_one_tap(
    family: Family, coach_client: TestClient, seed: Seed
) -> None:
    t = family.add("Чернетка", 6, family.own, hidden=True)
    assert set_level(family.admin, seed, "tournament", "read") == 204
    show = f"/tournaments/{t}/show"
    for path in ("/tournaments", f"/tournaments/{t}"):
        html = coach_client.get(path).text
        assert "не видно родинам" in html.lower() and show not in html
        assert show in family.admin.get(path).text
    token = {"csrf_token": coach_client.headers["X-CSRF-Token"]}
    assert coach_client.post(show, data=token).status_code == 403
    assert family.names() == []
    token = {"csrf_token": family.admin.headers["X-CSRF-Token"]}
    r = family.admin.post(f"{show}?back=list", data=token)
    assert r.status_code == 200 and "data-hidden-tournaments" not in r.text
    assert family.names() == ["Чернетка"]
    # The form says who will see a tournament and offers the clubs.
    assert "data-who-sees" in r.text and f'<option value="{family.own}"' in r.text


def test_a_removed_club_does_not_show_its_tournaments_to_all(family: Family, db: Session) -> None:
    gone = club(family.admin, "Клуб В")
    t = family.add("Чужий", 5, gone)
    row = db.get(MemberClub, gone)
    assert row is not None
    row.deleted_at = utcnow()
    db.commit()
    r = family.admin.delete(f"/api/v1/admin/trash/member_club/{gone}")
    assert r.status_code == 204, r.text
    now = family.admin.get(f"/api/v1/tournaments/{t}").json()
    assert (now["member_club_id"], now["hidden"]) == (None, True)
    assert family.names() == []


def test_the_card_offers_the_other_clubs_when_there_is_nothing_of_the_own(family: Family) -> None:
    family.add("Чужий", 5, family.other)
    html = family.parent.get("/my/results").text
    assert "/my/tournaments?a=" in html and "вашого клубу поки немає" in html
    assert "Чужий" not in html
