"""The super-administrator's club switcher (owner's decision Q8-5, roles.md section 10.1):
only he moves his session to another club of the installation, also one where he has no
membership row; everybody else is refused."""

from __future__ import annotations

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.auth import club_switch
from app.core.models import AuditLog, Club, Role, User, UserClub
from tests.api.conftest_b import athlete
from tests.api.test_admin_rights import PASSWORD, RIGHTS, _signed_in, _staff
from tests.conftest import ADMIN_PASSWORD, COACH_PASSWORD, Seed, add_user, web_login

MENU = 'id="club-menu"'


def _club_b(db: Session) -> Club:
    other = Club(name="Club B", slug="club-b")
    db.add(other)
    db.flush()
    add_user(db, other, "admin_b", ADMIN_PASSWORD, Role.ADMIN)
    return other


def _names(client: TestClient) -> set[str]:
    r = client.get("/api/v1/athletes")
    assert r.status_code == 200, r.text
    return {a["last_name"] for a in r.json()["items"]}


def _switch(client: TestClient, club_id: str) -> int:
    return client.post(
        "/account/club", data={"club_id": club_id}, follow_redirects=False
    ).status_code


def test_superadmin_switches_to_a_club_without_his_row_and_back(
    app: FastAPI, admin_client: TestClient, db: Session, seed: Seed
) -> None:
    other = _club_b(db)
    athlete(admin_client, "Alpha", None)
    athlete(_signed_in(app, "admin_b", ADMIN_PASSWORD), "Beta", None)
    assert (
        db.scalar(
            select(UserClub).where(UserClub.user_id == seed.admin.id, UserClub.club_id == other.id)
        )
        is None
    )

    r = admin_client.post("/account/club", data={"club_id": other.id}, follow_redirects=False)
    assert r.status_code == 303 and r.headers["location"] == "/"
    # The cookies carrying a token of the club left are dropped.
    dropped = " ".join(r.headers.get_list("set-cookie"))
    for name, _path in club_switch.CLUB_SCOPED_COOKIES:
        assert name in dropped
    assert _names(admin_client) == {"Beta"}
    # He acts with the administrator's powers there, and still writes no membership row.
    assert admin_client.get("/admin/users").status_code == 200
    assert athlete(admin_client, "Gamma", None)
    assert (
        db.scalar(
            select(UserClub).where(UserClub.user_id == seed.admin.id, UserClub.club_id == other.id)
        )
        is None
    )
    page = admin_client.get("/").text
    assert f'data-club-choice="{other.id}"' in page and MENU in page

    entry = db.scalars(select(AuditLog).where(AuditLog.action == "club_switch")).one()
    assert entry.entity_type == "club" and entry.entity_id == other.id
    assert entry.club_id == other.id and entry.actor_id == seed.admin.id
    assert entry.changes == {"club": ["Test Club", "Club B"]}

    assert _switch(admin_client, seed.club.id) == 303
    assert _names(admin_client) == {"Alpha"}
    assert len(db.scalars(select(AuditLog).where(AuditLog.action == "club_switch")).all()) == 2
    # The club he is in already: nothing changes, nothing is recorded.
    assert _switch(admin_client, seed.club.id) == 303
    assert len(db.scalars(select(AuditLog).where(AuditLog.action == "club_switch")).all()) == 2


def test_menu_lists_the_clubs_and_is_hidden_with_one(
    admin_client: TestClient, db: Session, seed: Seed
) -> None:
    assert MENU not in admin_client.get("/").text
    other = _club_b(db)
    page = admin_client.get("/").text
    assert MENU in page and "data-club-menu-open" in page
    assert f'data-club-choice="{seed.club.id}"' in page and f'data-club-choice="{other.id}"' in page
    current = page.split(f'data-club-choice="{seed.club.id}"')[0].rsplit("<button", 1)[1]
    assert 'aria-checked="true"' in current


def test_unknown_or_missing_club_and_csrf(
    app: FastAPI, admin_client: TestClient, db: Session, seed: Seed
) -> None:
    other = _club_b(db)
    assert _switch(admin_client, "01ZZZZZZZZZZZZZZZZZZZZZZZZ") == 404
    assert _switch(admin_client, "") == 404
    assert admin_client.post("/api/v1/account/club", json={"club_id": "nope"}).status_code == 404
    assert admin_client.post("/api/v1/account/club", json={}).status_code == 422
    # Without the CSRF token the switch is refused.
    bare = TestClient(app)
    web_login(bare, "admin", ADMIN_PASSWORD)
    del bare.headers["X-CSRF-Token"]
    assert _switch(bare, other.id) == 403
    assert bare.post("/api/v1/account/club", json={"club_id": other.id}).status_code == 403
    assert not db.scalars(select(AuditLog).where(AuditLog.action == "club_switch")).all()


def test_api_twin(admin_client: TestClient, db: Session, seed: Seed) -> None:
    other = _club_b(db)
    athlete(admin_client, "Alpha", None)
    r = admin_client.get("/api/v1/account/club")
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["current"] == seed.club.id
    assert {c["id"]: c["current"] for c in body["clubs"]} == {seed.club.id: True, other.id: False}
    r = admin_client.post("/api/v1/account/club", json={"club_id": other.id})
    assert r.status_code == 200, r.text
    assert r.json()["current"] == other.id
    assert _names(admin_client) == set()
    assert admin_client.get("/api/v1/account/club").json()["current"] == other.id
    assert db.scalars(select(AuditLog).where(AuditLog.action == "club_switch")).one()


def test_everybody_else_is_refused(
    app: FastAPI, admin_client: TestClient, db: Session, seed: Seed
) -> None:
    other = _club_b(db)
    _staff(admin_client, db, "deputy", "admin")
    helper = db.get(User, _staff(admin_client, db, "helper", "coach"))
    assert helper is not None
    r = admin_client.put(f"{RIGHTS}/people/{helper.id}", json={"enabled": True})
    assert r.status_code == 204, r.text
    # A plain administrator in his own club and a coach who is a member of club B too
    # get nothing either.
    db.add(UserClub(user_id=seed.coach.id, club_id=other.id, role=Role.COACH.value))
    db.commit()
    people = {
        "deputy": PASSWORD,
        "helper": PASSWORD,
        "coach": COACH_PASSWORD,
        "admin_b": ADMIN_PASSWORD,
    }
    for username, password in people.items():
        c = _signed_in(app, username, password)
        before = c.get("/api/v1/auth/me").json()["club"]["id"]
        assert MENU not in c.get("/").text, username
        target = seed.club.id if username == "admin_b" else other.id
        assert _switch(c, target) == 403, username
        assert _switch(c, "01ZZZZZZZZZZZZZZZZZZZZZZZZ") == 403, username
        assert c.get("/api/v1/account/club").status_code == 403, username
        assert c.post("/api/v1/account/club", json={"club_id": target}).status_code == 403, username
        assert c.get("/api/v1/auth/me").json()["club"]["id"] == before, username
    assert not db.scalars(select(AuditLog).where(AuditLog.action == "club_switch")).all()


def test_athlete_and_anonymous_are_refused(
    app: FastAPI, client: TestClient, db: Session, seed: Seed
) -> None:
    other = _club_b(db)
    add_user(db, seed.club, "pupil", PASSWORD, Role.ATHLETE)
    c = _signed_in(app, "pupil")
    assert MENU not in c.get("/").text
    assert _switch(c, other.id) == 403
    assert c.get("/api/v1/account/club").status_code == 403
    assert c.post("/api/v1/account/club", json={"club_id": other.id}).status_code == 403
    assert c.get("/api/v1/auth/me").json()["club"]["id"] == seed.club.id
    # Nobody signed in: refused (the CSRF check comes first for the posts).
    assert _switch(client, other.id) == 403
    assert client.get("/api/v1/account/club").status_code == 401
    assert client.post("/api/v1/account/club", json={"club_id": other.id}).status_code == 403
    assert not db.scalars(select(AuditLog).where(AuditLog.action == "club_switch")).all()


def test_superadmin_is_not_listed_in_the_club_entered(
    app: FastAPI, admin_client: TestClient, db: Session, seed: Seed
) -> None:
    other = _club_b(db)
    assert _switch(admin_client, other.id) == 303
    admin_b = _signed_in(app, "admin_b", ADMIN_PASSWORD)
    lists = (
        "/admin/users",
        "/admin/coaches",
        "/notifications/rules/new",
        "/api/v1/admin/users",
    )
    for c in (admin_client, admin_b):
        for url in lists:
            r = c.get(url)
            assert r.status_code == 200, (url, r.status_code)
            assert seed.admin.id not in r.text, url
            assert "admin_b" in r.text or "Admin_B" in r.text, url


def test_labels_are_ukrainian(admin_client: TestClient, db: Session) -> None:
    other = _club_b(db)
    assert "Клуб" in admin_client.get("/").text.split(MENU)[1]
    r = admin_client.post("/account/club", data={"club_id": other.id})
    assert r.status_code == 200
    assert "Ви перейшли до іншого клубу" in r.text
    assert "Перехід до іншого клубу" in admin_client.get("/admin/audit").text


def test_superadmin_session_in_another_club_ends_with_the_flag(
    app: FastAPI, admin_client: TestClient, db: Session, seed: Seed
) -> None:
    other = _club_b(db)
    assert _switch(admin_client, other.id) == 303
    admin = db.get(User, seed.admin.id)
    assert admin is not None
    admin.is_superadmin = False
    db.commit()
    assert admin_client.get("/api/v1/auth/me").status_code == 401


def test_flag_revoked_in_his_own_club_keeps_the_session_but_not_the_menu(
    admin_client: TestClient, db: Session, seed: Seed
) -> None:
    other = _club_b(db)
    assert MENU in admin_client.get("/").text
    admin = db.get(User, seed.admin.id)
    assert admin is not None
    admin.is_superadmin = False
    db.commit()
    assert admin_client.get("/api/v1/auth/me").status_code == 200
    assert MENU not in admin_client.get("/").text
    assert _switch(admin_client, other.id) == 403
    assert admin_client.get("/api/v1/account/club").status_code == 403


@pytest.mark.parametrize("role", [Role.COACH, Role.ATHLETE])
def test_superadmin_keeps_full_rights_over_a_lower_row(
    admin_client: TestClient, db: Session, seed: Seed, role: Role
) -> None:
    other = _club_b(db)
    db.add(UserClub(user_id=seed.admin.id, club_id=other.id, role=role.value))
    db.commit()
    assert _switch(admin_client, other.id) == 303
    me = admin_client.get("/api/v1/auth/me").json()
    assert me["club"]["id"] == other.id and me["role"] == "admin"
    assert admin_client.get("/admin/users").status_code == 200
    assert admin_client.get("/api/v1/admin/users").status_code == 200
    assert MENU in admin_client.get("/").text
    r = admin_client.post("/api/v1/account/club", json={"club_id": seed.club.id})
    assert r.status_code == 200, r.text
    r = admin_client.post("/api/v1/account/club", json={"club_id": other.id})
    assert r.status_code == 200, r.text
    assert r.json()["current"] == other.id


def test_club_scoped_cookies_match_their_owners() -> None:
    from app.core.invitations import links
    from app.modules.attendance import qr_routes
    from app.modules.exchange import router as exchange

    assert set(club_switch.CLUB_SCOPED_COOKIES) == {
        (links.LINK_COOKIE, links.LINK_COOKIE_PATH),
        (exchange.RESUME_COOKIE, exchange.RESUME_PATH),
        (qr_routes.LINK_COOKIE, qr_routes.DEVICES_PATH),
    }
