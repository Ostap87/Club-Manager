"""The age rule cannot be gone round: an athlete has one own account, and a parent's
account is not the own account of a minor."""

from __future__ import annotations

from typing import Any

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.core.models import User
from app.modules.athletes.models import Athlete
from app.modules.portal.models import PortalLink
from tests.api.test_portal import (
    PASSWORD,
    _account,
    _athlete,
    _born,
    _dead,
    _invite,
    _join,
    _link,
)
from tests.conftest import Seed, page_csrf


def _user(db: Session, username: str) -> User:
    user = db.scalar(select(User).where(User.username == username))
    assert user is not None
    return user


def _candidate(account: dict[str, Any], user_id: str) -> dict[str, Any] | None:
    return next((c for c in account["candidates"] if c["user_id"] == user_id), None)


def _self_links(account: dict[str, Any]) -> list[dict[str, Any]]:
    return [x for x in account["links"] if x["relation"] == "self"]


# ---- one own account per athlete ---------------------------------------------------------


def test_the_second_own_invitation_dies_when_the_first_is_used(
    app: FastAPI, admin_client: TestClient
) -> None:
    teen = _athlete(admin_client, "Підліток", _born(16))
    one = _invite(admin_client, teen, "self")
    two = _invite(admin_client, teen, "self")
    assert _account(admin_client, teen)["relations"] == ["self", "parent"]
    _join(app, one["url"], "self_one")

    # The other link opens nothing and makes no account.
    _dead(app, two["url"], "self_two")
    account = _account(admin_client, teen)
    assert len(_self_links(account)) == 1
    assert [i["state"] for i in account["invitations"]] == ["void"]
    # The own account is not offered again; the parents still are.
    assert account["relations"] == ["parent"]
    r = admin_client.post(
        f"/api/v1/athletes/{teen}/account/invitations",
        json={"relation": "self", "display_name": ""},
    )
    assert r.status_code == 422 and "portal.error.relation.self_taken" in r.text, r.text
    _invite(admin_client, teen, "parent")


def test_two_own_invitations_accepted_at_one_moment(
    app: FastAPI, admin_client: TestClient, db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    teen = _athlete(admin_client, "Підліток", _born(16))
    one = _invite(admin_client, teen, "self")
    two = _invite(admin_client, teen, "self")
    _join(app, one["url"], "self_one")
    # Neither acceptance saw the other's account: the check finds nothing, the index does.
    monkeypatch.setattr("app.modules.portal.service.own_taken", lambda *_a: False)
    token = two["url"].rsplit("/", 1)[-1]
    with TestClient(app) as guest:
        assert guest.get(f"/invite/{token}").status_code == 200
        data = {
            "csrf_token": page_csrf(guest),
            "display_name": "Другий",
            "username": "self_two",
            "password": PASSWORD,
            "password2": PASSWORD,
        }
        r = guest.post(f"/invite/{token}", data=data, follow_redirects=False)
        assert r.status_code in (404, 410), r.text
        assert guest.get("/api/v1/auth/me").status_code == 401
    # Nothing of it stays: no account without a cabinet, and one own link as before.
    db.expire_all()
    assert db.scalar(select(User).where(User.username == "self_two")) is None
    links = db.scalars(select(PortalLink).where(PortalLink.athlete_id == teen)).all()
    assert [x.relation for x in links] == ["self"]


def test_the_page_does_not_offer_a_second_own_account(
    app: FastAPI, admin_client: TestClient
) -> None:
    adult = _athlete(admin_client, "Дорослий", _born(20))
    page = admin_client.get(f"/athletes/{adult}/account").text
    assert 'name="relation" value="self"' in page
    _join(app, _invite(admin_client, adult, "self")["url"], "adult_own")
    page = admin_client.get(f"/athletes/{adult}/account").text
    assert 'name="relation" value="self"' not in page
    assert "data-portal-invite" not in page and "data-portal-own-taken" in page
    # A form sent from a page opened before that is refused in words.
    r = admin_client.post(
        f"/athletes/{adult}/account/invite",
        data={"csrf_token": page_csrf(admin_client), "relation": "self", "display_name": ""},
    )
    assert r.status_code == 422 and "вже має власний обліковий запис" in r.text


def test_an_ended_own_account_gives_way_to_a_new_one(
    app: FastAPI, admin_client: TestClient
) -> None:
    adult = _athlete(admin_client, "Дорослий", _born(20))
    _join(app, _invite(admin_client, adult, "self")["url"], "first_own")
    link = _self_links(_account(admin_client, adult))[0]
    r = admin_client.delete(f"/api/v1/athletes/{adult}/account/links/{link['id']}")
    assert r.status_code == 204, r.text
    assert _account(admin_client, adult)["relations"] == ["self"]
    _join(app, _invite(admin_client, adult, "self")["url"], "second_own")
    assert len(_self_links(_account(admin_client, adult))) == 1


def test_an_existing_account_is_not_a_second_own_one(
    app: FastAPI, admin_client: TestClient, db: Session
) -> None:
    teen = _athlete(admin_client, "Підліток", _born(16))
    other = _athlete(admin_client, "Інший", _born(20))
    _join(app, _invite(admin_client, teen, "self")["url"], "teen_own")
    _join(app, _invite(admin_client, other, "self")["url"], "other_own")
    spare = _user(db, "other_own")

    found = _candidate(_account(admin_client, teen), spare.id)
    assert found is not None and found["relations"] == ["parent"]
    out = _link(admin_client, teen, expect=422, user_id=spare.id, relation="self")
    assert "portal.error.relation.self_taken" in str(out)
    assert len(_self_links(_account(admin_client, teen))) == 1


def test_the_database_keeps_one_own_account_per_athlete(
    app: FastAPI, admin_client: TestClient, db: Session, seed: Seed
) -> None:
    adult = _athlete(admin_client, "Дорослий", _born(20))
    small = _athlete(admin_client, "Мала", _born(9))
    _join(app, _invite(admin_client, adult, "self")["url"], "own_db")
    _join(app, _invite(admin_client, small, "parent")["url"], "mama_db")
    mama = _user(db, "mama_db")
    db.add(PortalLink(club_id=seed.club.id, user_id=mama.id, athlete_id=adult, relation="self"))
    with pytest.raises(IntegrityError):
        db.flush()
    db.rollback()
    # Two parents of one child are as welcome as before.
    _join(app, _invite(admin_client, small, "parent")["url"], "tato_db")
    assert [x["relation"] for x in _account(admin_client, small)["links"]] == ["parent"] * 2


# ---- a parent's account is not the own account of a minor ---------------------------------


def test_a_parents_account_is_not_the_own_account_of_a_minor(
    app: FastAPI, admin_client: TestClient, db: Session
) -> None:
    teen = _athlete(admin_client, "Підліток", _born(16))
    small = _athlete(admin_client, "Мала", _born(9))
    _join(app, _invite(admin_client, small, "parent")["url"], "mama_s")
    mama = _user(db, "mama_s")

    found = _candidate(_account(admin_client, teen), mama.id)
    assert found is not None and found["relations"] == ["parent"]
    out = _link(admin_client, teen, expect=422, user_id=mama.id, relation="self")
    assert "portal.error.relation.self_parent" in str(out)
    assert _account(admin_client, teen)["links"] == []

    # The page does not offer it: with this account alone there is no "as the athlete".
    page = admin_client.get(f"/athletes/{teen}/account").text
    assert '<option value="parent"' in page and '<option value="self"' not in page
    # With an account that can be the athlete's own, the parent's one is marked.
    gone = _athlete(admin_client, "Колишній", _born(30))
    _join(app, _invite(admin_client, gone, "self")["url"], "free_account")
    link = _self_links(_account(admin_client, gone))[0]
    assert admin_client.delete(f"/api/v1/athletes/{gone}/account/links/{link['id']}").is_success
    free = _candidate(_account(admin_client, teen), _user(db, "free_account").id)
    assert free is not None and free["relations"] == ["self", "parent"]
    page = admin_client.get(f"/athletes/{teen}/account").text
    assert '<option value="self"' in page and page.count("лише як батьки") == 1
    # A request made by hand is refused in words.
    r = admin_client.post(
        f"/athletes/{teen}/account/link",
        data={"csrf_token": page_csrf(admin_client), "user_id": mama.id, "relation": "self"},
    )
    assert r.status_code == 422 and "має доступ до кабінету дитини як батьки" in r.text
    assert _account(admin_client, teen)["links"] == []

    # As a parent the account is linked as before, and that access ends at 18.
    link = _link(admin_client, teen, user_id=mama.id, relation="parent")
    assert link["relation"] == "parent" and link["valid"] is True
    grown = db.get(Athlete, teen)
    assert grown is not None
    grown.birth_date = _born(18)
    db.commit()
    assert [(x["relation"], x["valid"]) for x in _account(admin_client, teen)["links"]] == [
        ("parent", False)
    ]


def test_an_adult_athlete_is_also_a_parent_in_either_order(
    app: FastAPI, admin_client: TestClient, db: Session
) -> None:
    # The own account first, the child after it.
    father = _athlete(admin_client, "Батько", _born(35))
    son = _athlete(admin_client, "Син", _born(8))
    c = _join(app, _invite(admin_client, father, "self")["url"], "batko")
    account = _user(db, "batko")
    found = _candidate(_account(admin_client, son), account.id)
    assert found is not None and found["relations"] == ["parent"]
    _link(admin_client, son, user_id=account.id, relation="parent")
    assert {m["id"] for m in c.get("/api/v1/my/athletes").json()} == {father, son}

    # The child first: the parent starts training later, and the same account becomes
    # the own one of the adult's record.
    mother = _athlete(admin_client, "Мати", _born(33))
    daughter = _athlete(admin_client, "Донька", _born(7))
    c2 = _join(app, _invite(admin_client, daughter, "parent")["url"], "maty")
    account2 = _user(db, "maty")
    found = _candidate(_account(admin_client, mother), account2.id)
    assert found is not None and found["relations"] == ["self"]
    _link(admin_client, mother, user_id=account2.id, relation="self")
    assert {m["id"] for m in c2.get("/api/v1/my/athletes").json()} == {mother, daughter}

    # An account is the own one of one person only.
    stranger = _athlete(admin_client, "Сторонній", _born(40))
    assert _candidate(_account(admin_client, stranger), account2.id) is None
    out = _link(admin_client, stranger, expect=422, user_id=account2.id, relation="self")
    assert "portal.error.account" in str(out)
