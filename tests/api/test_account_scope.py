"""Who may change the sign-in data of an account (``app.core.rbac.account_scope``): every
path, page and API, from the side that must be refused."""

from __future__ import annotations

from collections.abc import Iterator
from typing import Any

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

from app.core.models import ClubRole, Role, User, UserClub
from app.core.rbac.account_scope import MESSAGE
from tests.api.test_admin_rights import _club_b, _signed_in
from tests.conftest import ADMIN_PASSWORD, COACH_PASSWORD, Seed, add_user

NEW = "Brand-New-Pass-2026"
ADDRESS = "person@example.com"


@pytest.fixture
def other(db: Session, seed: Seed) -> str:
    """The id of a second club, with an administrator "admin_b"."""
    return _club_b(db)[0].id


@pytest.fixture
def manager(app: FastAPI, other: str) -> Iterator[TestClient]:
    with _signed_in(app, "admin_b", ADMIN_PASSWORD) as c:
        yield c


def _person(db: Session, seed: Seed, other: str, kind: str) -> User:
    """A coach of the second club who also belongs to the first one."""
    role = Role.ADMIN if kind == "admin" else Role.COACH
    user = add_user(db, seed.club, "person", COACH_PASSWORD, role)
    if kind == "powers":
        membership = db.get(UserClub, (user.id, seed.club.id))
        assert membership is not None
        membership.admin_rights = True
    db.add(UserClub(user_id=user.id, club_id=other, role=Role.COACH.value))
    user.email = ADDRESS
    user.totp_enabled = True
    db.commit()
    return user


def _state(db: Session, user_id: str) -> tuple[Any, ...]:
    db.expire_all()
    u = db.get(User, user_id)
    assert u is not None
    return u.password_hash, u.email, u.is_active, u.deleted_at, u.totp_enabled


def _api(c: TestClient, user_id: str) -> dict[str, Any]:
    url = f"/api/v1/admin/users/{user_id}"
    base = {"display_name": "Person", "is_active": True}
    return {
        "password": lambda: c.post(f"{url}/password", json={"password": NEW}),
        "reset link": lambda: c.post(f"{url}/reset-link"),
        "address": lambda: c.patch(url, json={**base, "email": "new@example.com"}),
        "no address": lambda: c.patch(url, json={**base, "email": None}),
        "block": lambda: c.patch(url, json={**base, "is_active": False}),
        "sessions": lambda: c.post(f"{url}/revoke-sessions"),
        "delete": lambda: c.delete(url),
        "restore": lambda: c.post(f"{url}/restore"),
        "two-step": lambda: c.post(f"/api/v1/auth/2fa/users/{user_id}/reset"),
    }


def _web(c: TestClient, user_id: str) -> dict[str, Any]:
    url = f"/admin/users/{user_id}"
    form = {"display_name": "Person", "role": "coach", "email_field": "1", "email": ADDRESS}

    def post(path: str, **data: str) -> Any:
        return c.post(path, data=data, follow_redirects=False)

    return {
        "password": lambda: post(f"{url}/password", password=NEW),
        "reset link": lambda: post(f"{url}/reset-link"),
        "address": lambda: post(url, **{**form, "is_active": "true", "email": "new@example.com"}),
        "block": lambda: post(url, **form),
        "sessions": lambda: post(f"{url}/sessions/revoke"),
        "delete": lambda: post(f"{url}/delete"),
        "restore": lambda: post(f"{url}/restore"),
    }


@pytest.mark.parametrize("kind", ["admin", "powers"])
def test_protected_account_is_refused_on_every_path(
    app: FastAPI, manager: TestClient, db: Session, seed: Seed, other: str, kind: str
) -> None:
    person = _person(db, seed, other, kind)
    before = _state(db, person.id)
    with _signed_in_pending(app) as phone:
        for name, call in _api(manager, person.id).items():
            r = call()
            assert r.status_code == 403, (name, r.text)
            assert seed.club.name not in r.text and seed.club.id not in r.text
            assert r.json()["message"] == MESSAGE, name
        for name, call in _web(manager, person.id).items():
            r = call()
            assert r.status_code == 403, (name, r.text)
            assert seed.club.name not in r.text
        r = manager.post(f"/admin/2fa/{person.id}/reset", follow_redirects=False)
        assert f"error:{MESSAGE}" in r.headers["set-cookie"]
        assert _state(db, person.id) == before
        assert phone.get("/login/2fa").status_code == 200  # the sign-in begun is still there


def _signed_in_pending(app: FastAPI) -> TestClient:
    c = TestClient(app)
    r = c.post("/api/v1/auth/login", json={"username": "person", "password": COACH_PASSWORD})
    assert r.status_code == 200 and r.json()["two_factor_required"] is True
    return c


def test_page_offers_only_what_the_club_decides(
    manager: TestClient, db: Session, seed: Seed, other: str
) -> None:
    person = _person(db, seed, other, "admin")
    page = manager.get(f"/admin/users/{person.id}").text
    for part in ("/password", "/reset-link", "/sessions/revoke", "/delete"):
        assert f'action="/admin/users/{person.id}{part}"' not in page
    assert seed.club.name not in page and "Ви не можете змінити пароль" in page
    assert "bg-tint/55" in page.split('id="f-email"')[0].rsplit("<input", 1)[1]
    listed = {u["username"]: u for u in manager.get("/api/v1/auth/2fa/users").json()}
    assert listed["person"]["can_reset"] is False
    assert f"/admin/2fa/{person.id}/reset" not in manager.get("/admin/2fa").text
    # The role in the club stays the club's: the form as the page sends it saves.
    form = {"display_name": "Person B", "role": "assistant", "is_active": "true"}
    r = manager.post(
        f"/admin/users/{person.id}",
        data={**form, "email_field": "1", "email": ADDRESS},
        follow_redirects=False,
    )
    assert r.status_code == 303, r.text
    db.expire_all()
    here, there = (db.get(UserClub, (person.id, c)) for c in (other, seed.club.id))
    assert here is not None and here.club_role == ClubRole.ASSISTANT.value
    assert there is not None and there.role == Role.ADMIN.value


def test_deleted_protected_account_is_not_offered_for_restoring(
    manager: TestClient, admin_client: TestClient, db: Session, seed: Seed, other: str
) -> None:
    person = _person(db, seed, other, "admin")
    add_user(db, seed.club, "second", ADMIN_PASSWORD, Role.ADMIN)
    assert admin_client.delete(f"/api/v1/admin/users/{person.id}").status_code == 204
    assert f"/admin/users/{person.id}/restore" not in manager.get("/admin/users?deleted=1").text
    assert manager.post(f"/api/v1/admin/users/{person.id}/restore").status_code == 403
    assert f"/admin/users/{person.id}/restore" in admin_client.get("/admin/users?deleted=1").text
    assert admin_client.post(f"/api/v1/admin/users/{person.id}/restore").status_code == 204


def test_others_are_managed_as_before(
    manager: TestClient, admin_client: TestClient, db: Session, seed: Seed, other: str
) -> None:
    """A coach of two clubs without the powers anywhere; and the super-administrator, who
    changes a protected account."""
    person = _person(db, seed, other, "coach")
    for name in ("password", "address", "sessions", "two-step", "block"):
        assert _api(manager, person.id)[name]().status_code in (200, 204), name
    membership = db.get(UserClub, (person.id, seed.club.id))
    assert membership is not None
    membership.set_club_role(ClubRole.ADMIN)
    db.commit()
    assert _api(manager, person.id)["password"]().status_code == 403
    for name in ("password", "sessions", "two-step"):
        assert _api(admin_client, person.id)[name]().status_code in (200, 204), name


def test_protected_person_may_send_a_link_and_change_the_address_of_their_own(
    app: FastAPI, db: Session, seed: Seed, other: str
) -> None:
    """From the page of the club they administer; the password and two-step sign-in of
    one's own are changed on one's own pages, which ask for the password."""
    me = add_user(db, seed.club, "person", ADMIN_PASSWORD, Role.ADMIN)
    db.add(UserClub(user_id=me.id, club_id=other, role=Role.ADMIN.value))
    db.commit()
    with _signed_in(app, "person", ADMIN_PASSWORD) as c:
        calls = _api(c, me.id)
        assert calls["address"]().status_code == 200
        assert calls["reset link"]().status_code == 422  # allowed; no mail is set up here
        for name in ("password", "two-step"):
            assert calls[name]().status_code == 403, name
