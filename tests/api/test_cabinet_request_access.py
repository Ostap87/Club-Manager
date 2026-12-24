"""A request to change an athlete's data is applied only while the account that sent it
still has the athlete's cabinet: a parent's one ends on the 18th birthday."""

from __future__ import annotations

from datetime import timedelta

from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.db import utcnow
from app.core.models import ChangeRequest, ChangeStatus
from app.modules.athletes.models import Athlete
from app.modules.portal.models import PortalLink
from tests.api.test_portal import _athlete, _born, _invite, _join
from tests.conftest import page_csrf


def _ask(parent: TestClient, athlete_id: str) -> None:
    r = parent.post(
        f"/api/v1/my/athletes/{athlete_id}/changes",
        json={"phone": "+380931112233", "address": "Нова адреса"},
    )
    assert r.status_code == 200, r.text


def _requests(db: Session, athlete_id: str) -> list[ChangeRequest]:
    db.expire_all()
    return list(db.scalars(select(ChangeRequest).where(ChangeRequest.entity_id == athlete_id)))


def _comes_of_age(db: Session, athlete_id: str) -> None:
    athlete = db.get(Athlete, athlete_id)
    assert athlete is not None
    athlete.birth_date = _born(18)
    db.commit()


def test_a_parents_request_is_not_applied_after_the_18th_birthday(
    app: FastAPI, admin_client: TestClient, db: Session
) -> None:
    kid = _athlete(admin_client, "Майже", _born(17))
    parent = _join(app, _invite(admin_client, kid, "parent")["url"], "mama_17")
    _ask(parent, kid)
    _comes_of_age(db, kid)
    assert parent.get("/api/v1/my/athletes").json() == []
    waiting = _requests(db, kid)
    assert [c.status for c in waiting] == [ChangeStatus.PENDING.value] * len(waiting) and waiting

    first = waiting[0]
    r = admin_client.post(f"/api/v1/changes/{first.id}/approve", json={})
    assert r.status_code == 409, r.text
    assert r.json()["detail"] == "author_lost_access" and "18" in r.json()["message"]
    # The same from the page: the request's own page says what happened.
    for cr in waiting[1:]:
        r = admin_client.post(
            f"/changes/{cr.id}/approve",
            data={"csrf_token": page_csrf(admin_client)},
            follow_redirects=False,
        )
        assert r.status_code == 303 and r.headers["location"] == f"/changes/{cr.id}", r.text
    shown = admin_client.get(f"/changes/{first.id}").text
    assert "доступ батьків до кабінету припинився" in shown

    closed = _requests(db, kid)
    assert {c.status for c in closed} == {ChangeStatus.WITHDRAWN.value}
    assert all("18" in (c.decision_note or "") for c in closed)
    athlete = db.get(Athlete, kid)
    assert athlete is not None
    assert athlete.phone == "+380501112233" and athlete.address is None
    # Decided: a second try finds nothing to decide.
    r = admin_client.post(f"/api/v1/changes/{first.id}/approve", json={})
    assert r.status_code == 404, r.text


def test_a_request_outlives_nothing_but_the_link(
    app: FastAPI, admin_client: TestClient, db: Session
) -> None:
    # A link taken away behind the service's back (the row marked ended): the same.
    kid = _athlete(admin_client, "Дитина", _born(10))
    parent = _join(app, _invite(admin_client, kid, "parent")["url"], "mama_10")
    _ask(parent, kid)
    link = db.scalar(select(PortalLink).where(PortalLink.athlete_id == kid))
    assert link is not None
    link.ended_at = utcnow() - timedelta(minutes=1)
    db.commit()
    cr = _requests(db, kid)[0]
    r = admin_client.post(f"/api/v1/changes/{cr.id}/approve", json={})
    assert r.status_code == 409 and r.json()["detail"] == "author_lost_access", r.text
    assert "18" not in r.json()["message"]
    assert {c.status for c in _requests(db, kid)} >= {ChangeStatus.WITHDRAWN.value}


def test_requests_of_valid_accounts_and_of_the_staff_are_applied(
    app: FastAPI, admin_client: TestClient, db: Session
) -> None:
    # The own account of somebody who has just come of age keeps asking and being heard.
    teen = _athlete(admin_client, "Сам", _born(17))
    own = _join(app, _invite(admin_client, teen, "self")["url"], "sam_17")
    _ask(own, teen)
    _comes_of_age(db, teen)
    for cr in _requests(db, teen):
        # The family phone may be on another record too: confirmed.
        r = admin_client.post(f"/api/v1/changes/{cr.id}/approve", json={"confirm": True})
        assert r.status_code == 200 and r.json()["status"] == "approved", r.text
    athlete = db.get(Athlete, teen)
    assert athlete is not None
    assert athlete.phone == "+380931112233" and athlete.address == "Нова адреса"

    # A parent of a child still under 18.
    kid = _athlete(admin_client, "Дитина", _born(10))
    parent = _join(app, _invite(admin_client, kid, "parent")["url"], "mama_ok")
    _ask(parent, kid)
    for cr in _requests(db, kid):
        # The family phone may be on another record too: confirmed.
        r = admin_client.post(f"/api/v1/changes/{cr.id}/approve", json={"confirm": True})
        assert r.status_code == 200 and r.json()["status"] == "approved", r.text


LAPSED = "Доступ автора припинився, запит не буде застосовано"


def test_a_lapsed_request_is_marked_before_anybody_decides(
    app: FastAPI, admin_client: TestClient, db: Session
) -> None:
    kid = _athlete(admin_client, "Майже", _born(17))
    parent = _join(app, _invite(admin_client, kid, "parent")["url"], "mama_17")
    _ask(parent, kid)
    other = _athlete(admin_client, "Дитина", _born(10))
    still = _join(app, _invite(admin_client, other, "parent")["url"], "mama_10")
    _ask(still, other)
    waiting = _requests(db, kid)
    assert LAPSED not in admin_client.get("/admin/changes").text
    for cr in waiting:
        page = admin_client.get(f"/changes/{cr.id}").text
        assert LAPSED not in page and "/approve" in page and "data-change-close" not in page

    _comes_of_age(db, kid)
    # The list marks the requests of the grown child's parent, and only them.
    assert admin_client.get("/admin/changes").text.count(LAPSED) == len(waiting)
    fine = _requests(db, other)[0]
    page = admin_client.get(f"/changes/{fine.id}").text
    assert LAPSED not in page and "/approve" in page
    # Its page says why and offers nothing but closing it.
    first = waiting[0]
    page = admin_client.get(f"/changes/{first.id}").text
    assert LAPSED in page and "18" in page and "data-change-close" in page
    assert "/approve" not in page and "/reject" not in page
    r = admin_client.post(
        f"/changes/{first.id}/close",
        data={"csrf_token": page_csrf(admin_client)},
        follow_redirects=False,
    )
    assert r.status_code == 303, r.text
    db.expire_all()
    closed = db.get(ChangeRequest, first.id)
    assert closed is not None and closed.status == ChangeStatus.WITHDRAWN.value
    assert "18" in (closed.decision_note or "")
    athlete = db.get(Athlete, kid)
    assert athlete is not None and athlete.phone == "+380501112233"
    # Closing is for these alone: a request whose author still has the access stays.
    r = admin_client.post(
        f"/changes/{fine.id}/close",
        data={"csrf_token": page_csrf(admin_client)},
        follow_redirects=False,
    )
    assert r.status_code == 303
    db.expire_all()
    kept = db.get(ChangeRequest, fine.id)
    assert kept is not None and kept.status == ChangeStatus.PENDING.value
    # The API says so too.
    r = admin_client.get(f"/api/v1/changes/{fine.id}")
    assert r.json()["author_lost_access"] is None
    rest = [c for c in _requests(db, kid) if c.status == ChangeStatus.PENDING.value]
    for cr in rest:
        assert "18" in admin_client.get(f"/api/v1/changes/{cr.id}").json()["author_lost_access"]
