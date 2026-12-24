"""Invitations: an administrator's one-time link, the invited person's own account."""

from __future__ import annotations

import logging
from datetime import timedelta
from types import SimpleNamespace
from typing import Any

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.db import utcnow
from app.core.invitations.links import LINK_COOKIE, MaskInviteToken, invite_link
from app.core.models import AuditLog, Invitation, PermissionGrant, User, UserClub
from app.modules.athletes.models import MemberClub
from tests.api.conftest_b import athlete, club
from tests.conftest import ADMIN_PASSWORD, Seed, make_settings, page_csrf, web_login

PASSWORD = "Long-Enough-Pass-2026"


def _invite(admin: TestClient, expect: int = 201, **body: Any) -> dict[str, Any]:
    r = admin.post("/api/v1/admin/invitations", json=body)
    assert r.status_code == expect, r.text
    return dict(r.json())


def _waiting(admin: TestClient) -> list[dict[str, Any]]:
    r = admin.get("/api/v1/admin/invitations")
    assert r.status_code == 200, r.text
    return list(r.json())


def _join(client: TestClient, token: str, **over: str) -> Any:
    data = {
        "csrf_token": page_csrf(client),  # the pre-session token of the login page
        "display_name": "Тарас Новий",
        "username": "taras",
        "password": PASSWORD,
        "password2": PASSWORD,
        **over,
    }
    return client.post(f"/invite/{token}", data=data, follow_redirects=False)


def test_coach_joins_by_link(
    app: FastAPI, admin_client: TestClient, db: Session, seed: Seed
) -> None:
    south, north = club(admin_client, "Південь"), club(admin_client, "Північ")
    mine, other = athlete(admin_client, "Свій", south), athlete(admin_client, "Чужий", north)
    inv = _invite(
        admin_client,
        role="assistant",
        display_name="Тарас",
        options={"member_clubs": [south, "no-such-club"]},
    )
    token = inv["token"]
    assert inv["url"] == f"http://testserver/invite/{token}" and inv["state"] == "pending"
    assert (inv["role"], inv["tier"]) == ("assistant", "coach")
    assert inv["options"] == {"member_clubs": [south]}  # unknown ids are dropped
    # Only a hash is kept, and the list never shows the link again.
    row = db.scalar(select(Invitation).where(Invitation.id == inv["id"]))
    assert row is not None and row.token_hash != token and len(row.token_hash) == 64
    listed = _waiting(admin_client)
    assert [i["id"] for i in listed] == [inv["id"]] and "token" not in listed[0]
    hours = (
        row.expires_at.replace(tzinfo=None) - row.created_at.replace(tzinfo=None)
    ).total_seconds()
    assert 71.9 * 3600 < hours < 72.1 * 3600

    with TestClient(app) as guest:
        page = guest.get(f"/invite/{token}")
        assert page.status_code == 200 and page.headers["referrer-policy"] == "no-referrer"
        assert "data-invite-form" in page.text and 'value="Тарас"' in page.text
        assert seed.club.name in page.text and "data-pw-rules" in page.text
        # What the person types is checked like any new account.
        r = _join(guest, token, password2="Other-Pass-2026-x")
        assert r.status_code == 400 and "Паролі не збігаються" in r.text
        assert _join(guest, token, password="short", password2="short").status_code == 400
        r = _join(guest, token, username="coach")  # taken
        assert r.status_code == 400 and "Такий логін уже існує" in r.text
        assert 'value="Тарас Новий"' in r.text  # what was typed stays
        assert _join(guest, token, username="a b").status_code == 400
        assert _join(guest, token, display_name=" ").status_code == 400
        assert db.scalar(select(User).where(User.username == "taras")) is None

        r = _join(guest, token)
        assert r.status_code == 303 and r.headers["location"] == "/me?first=1#contacts-h"
        me = guest.get("/api/v1/auth/me").json()
        assert (me["username"], me["display_name"], me["role"]) == ("taras", "Тарас Новий", "coach")
        assert me["club_role"] == "assistant"
        assert me["must_change_password"] is False
        # The role's defaults and the member club chosen by the administrator are in force.
        assert me["permissions"]["athlete.core"] != "none"
        ids = {a["id"] for a in guest.get("/api/v1/athletes").json()["items"]}
        assert mine in ids and other not in ids
        assert guest.get("/admin/users", follow_redirects=False).status_code == 403

    # One time only.
    assert _waiting(admin_client) == []
    with TestClient(app) as again:
        gone = again.get(f"/invite/{token}")
        assert gone.status_code == 410 and 'data-invite-gone="accepted"' in gone.text
        assert again.get(f"/api/v1/invitations/{token}").status_code == 410
    db.expire_all()
    user = db.scalar(select(User).where(User.username == "taras"))
    assert user is not None and user.created_by == seed.admin.id
    accepted = db.scalars(select(AuditLog).where(AuditLog.action == "invitation_accepted")).all()
    assert [(a.entity_id, a.actor_id) for a in accepted] == [(user.id, user.id)]
    assert "invited by" in (accepted[0].summary or "") and seed.admin.id in (
        accepted[0].summary or ""
    )
    # The account row is the newcomer's own act in this club; the levels are the
    # inviting administrator's.
    created = db.scalars(
        select(AuditLog).where(AuditLog.entity_type == "user", AuditLog.entity_id == user.id)
    ).all()
    assert {(a.action, a.actor_id, a.club_id) for a in created} >= {
        ("create", user.id, seed.club.id)
    }
    assert all(a.club_id == seed.club.id for a in created)
    # The role brings its defaults: no preset is copied into own levels.
    assert db.scalars(select(AuditLog).where(AuditLog.action == "permission_preset")).all() == []
    assert db.scalars(select(PermissionGrant).where(PermissionGrant.user_id == user.id)).all() == []
    membership = db.get(UserClub, (user.id, seed.club.id))
    assert membership is not None and membership.club_role == "assistant"
    assert membership.inherit_defaults
    assert token not in " ".join(
        str(a.changes) + str(a.summary) for a in db.scalars(select(AuditLog))
    )


def test_expired_renewed_revoked(app: FastAPI, admin_client: TestClient, db: Session) -> None:
    inv = _invite(admin_client, role="coach")
    old = inv["token"]
    row = db.get(Invitation, inv["id"])
    assert row is not None
    row.expires_at = utcnow() - timedelta(minutes=1)
    db.commit()
    assert _waiting(admin_client)[0]["state"] == "expired"
    with TestClient(app) as guest:
        gone = guest.get(f"/invite/{old}")
        assert gone.status_code == 410 and 'data-invite-gone="expired"' in gone.text
        body = {"token": old, "username": "late", "display_name": "Late", "password": PASSWORD}
        r = guest.post("/api/v1/invitations/accept", json=body)
        assert r.status_code == 410 and r.json()["detail"]["state"] == "expired"
        assert guest.get("/invite/not-a-real-token").status_code == 404
        assert guest.get("/api/v1/invitations/not-a-real-token").status_code == 404

        # A new link for the same invitation: the old one is dead, the new one works.
        r = admin_client.post(f"/api/v1/admin/invitations/{inv['id']}/renew")
        assert r.status_code == 201, r.text
        new = r.json()["token"]
        assert new != old and r.json()["id"] == inv["id"] and r.json()["state"] == "pending"
        assert guest.get(f"/invite/{old}").status_code == 404
        info = guest.get(f"/api/v1/invitations/{new}")
        assert info.status_code == 200 and info.json()["role"] == "coach"

        # Cancelled: the link stops working and cannot be renewed.
        assert admin_client.delete(f"/api/v1/admin/invitations/{inv['id']}").status_code == 204
        gone = guest.get(f"/invite/{new}")
        assert gone.status_code == 410 and 'data-invite-gone="revoked"' in gone.text
        assert _join(guest, new).status_code == 410
    assert _waiting(admin_client) == []
    assert admin_client.post(f"/api/v1/admin/invitations/{inv['id']}/renew").status_code == 404
    assert admin_client.delete(f"/api/v1/admin/invitations/{inv['id']}").status_code == 404
    assert db.scalar(select(User).where(User.username.in_(["late", "taras"]))) is None


def test_admin_side_pages_and_an_invited_administrator(
    app: FastAPI, admin_client: TestClient, db: Session
) -> None:
    south = club(admin_client, "Південь")
    page = admin_client.get("/admin/users").text
    assert "data-invite-open" in page and 'action="/admin/invitations"' in page
    assert "data-invite-clubs" in page and f'value="{south}"' in page
    assert "data-invitations" not in page and "data-invite-link" not in page

    # The form: the link is on the answer page once, and never in an address.
    r = admin_client.post(
        "/admin/invitations",
        data={"display_name": "Олена", "role": "admin"},
        follow_redirects=False,
    )
    assert r.status_code == 303 and r.headers["location"] == "/admin/users"
    assert "httponly" in r.headers["set-cookie"].lower()

    def shown() -> str:
        page = admin_client.get("/admin/users").text
        assert "data-invite-link" in page and 'data-invitation="pending"' in page
        return page.split('id="invite-url" type="text" readonly value="')[1].split('"')[0]

    url = shown()
    token = url.rsplit("/", 1)[1]
    assert url.startswith("http://testserver/invite/") and len(token) > 40
    assert shown() == url  # reloading neither repeats the request nor loses the link
    row = db.scalar(select(Invitation))
    assert row is not None and (row.role, row.preset, row.options) == ("admin", None, {})
    assert len(_waiting(admin_client)) == 1
    # Without the short-lived cookie the page has no link: it is not stored anywhere.
    kept = admin_client.cookies.get(LINK_COOKIE)
    admin_client.cookies.delete(LINK_COOKIE)
    page = admin_client.get("/admin/users").text
    assert "data-invite-link" not in page and "Олена" in page and token not in page
    assert kept is not None and kept.endswith(token)

    # A new link from the list, then the JSON API of the invited person.
    r = admin_client.post(f"/admin/invitations/{row.id}/renew", follow_redirects=False)
    assert r.status_code == 303
    old, token = token, shown().rsplit("/", 1)[1]
    assert token != old
    with TestClient(app) as guest:
        body = {"token": token, "username": "olena", "display_name": "Олена", "password": "x"}
        r = guest.post("/api/v1/invitations/accept", json=body)
        assert r.status_code == 422 and "password" in r.json()["detail"]["errors"]
        r = guest.post("/api/v1/invitations/accept", json={**body, "password": PASSWORD})
        # An administrator's account is not created without the e-mail to recover it.
        assert r.status_code == 422 and "email" in r.json()["detail"]["errors"]
        body["email"] = "olena@club.example"
        r = guest.post("/api/v1/invitations/accept", json={**body, "password": PASSWORD})
        assert r.status_code == 201, r.text
        assert (r.json()["username"], r.json()["role"], r.json()["next"]) == (
            "olena",
            "admin",
            None,
        )
        assert guest.get("/api/v1/auth/me").json()["role"] == "admin"
        assert guest.get("/admin/users").status_code == 200
        r = guest.post("/api/v1/invitations/accept", json={**body, "password": PASSWORD})
        assert r.status_code == 409  # signed in now
    with TestClient(app) as other_guest:
        r = other_guest.post("/api/v1/invitations/accept", json={**body, "password": PASSWORD})
        assert r.status_code == 410
    # Used: the page stops showing the link although the cookie is still there.
    assert "data-invite-link" not in admin_client.get("/admin/users").text

    # Cancelling from the list.
    other = _invite(admin_client, role="coach", display_name="Зайвий")
    r = admin_client.post(f"/admin/invitations/{other['id']}/revoke", follow_redirects=False)
    assert r.status_code == 303
    assert "Зайвий" not in admin_client.get("/admin/users").text


def test_who_may_invite_and_what_is_refused(
    app: FastAPI, admin_client: TestClient, coach_client: TestClient, db: Session
) -> None:
    assert coach_client.get("/api/v1/admin/invitations").status_code == 403
    assert coach_client.post("/api/v1/admin/invitations", json={"role": "coach"}).status_code == 403
    assert coach_client.post("/admin/invitations", data={"role": "coach"}).status_code == 403
    with TestClient(app) as guest:
        r = guest.post("/api/v1/admin/invitations", json={"role": "coach"})
        assert r.status_code in (401, 403)

    errors = _invite(admin_client, 422, role="athlete")["detail"]["errors"]
    assert "role" in errors
    assert "preset" in _invite(admin_client, 422, role="coach", preset="boss")["detail"]["errors"]
    r = admin_client.post("/admin/invitations", data={"role": "owner", "display_name": "Хтось"})
    assert r.status_code == 400 and 'value="Хтось"' in r.text and "data-invite-link" not in r.text
    assert _waiting(admin_client) == []

    # Somebody is already signed in in this browser: the link asks to sign out first.
    token = _invite(admin_client, role="coach", preset="viewer")["token"]
    page = coach_client.get(f"/invite/{token}")
    assert page.status_code == 200 and "data-invite-signed-in" in page.text
    assert "data-invite-form" not in page.text
    r = coach_client.post(
        f"/invite/{token}",
        data={
            "display_name": "Я",
            "username": "second",
            "password": PASSWORD,
            "password2": PASSWORD,
        },
    )
    assert "data-invite-signed-in" in r.text
    body = {"token": token, "username": "second", "display_name": "Я", "password": PASSWORD}
    assert coach_client.post("/api/v1/invitations/accept", json=body).status_code == 409
    assert db.scalar(select(User).where(User.username == "second")) is None
    assert _waiting(admin_client)[0]["state"] == "pending"
    # A form post needs the CSRF token of the page like any other.
    with TestClient(app) as guest:
        guest.get(f"/invite/{token}")
        r = guest.post(f"/invite/{token}", data={"username": "second", "password": PASSWORD})
        assert r.status_code == 403
    # A role typed into the form by hand is not echoed into the page's script.
    r = admin_client.post("/admin/invitations", data={"role": "x', evil: 1, z: '"})
    assert r.status_code == 400 and "evil" not in r.text


def test_an_invitation_is_worth_its_administrator(
    app: FastAPI, admin_client: TestClient, db: Session, seed: Seed
) -> None:
    south = club(admin_client, "Південь")
    second = admin_client.post(
        "/api/v1/admin/users",
        json={
            "username": "second",
            "display_name": "Другий",
            "role": "admin",
            "password": PASSWORD,
            "email": "second@club.example",
        },
    )
    assert second.status_code == 201, second.text
    second_id = second.json()["id"]
    body = {"username": "late", "display_name": "Пізній", "password": PASSWORD}
    with TestClient(app) as other:
        web_login(other, "second", PASSWORD)
        r = other.post(
            "/api/v1/auth/password",
            json={"current_password": PASSWORD, "new_password": PASSWORD + "-2"},
        )
        assert r.status_code == 204, r.text
        web_login(other, "second", PASSWORD + "-2")
        # An administrator who is not the super-administrator invites no administrators.
        assert _invite(other, 403, role="admin")["message"] == "admin.users.error.superadmin_only"
        tokens = [_invite(other, role=role)["token"] for role in ("head_coach", "coach", "coach")]
    with TestClient(app) as guest:
        # Demoted: the invitations of that person stop working and leave the list.
        r = admin_client.patch(
            f"/api/v1/admin/users/{second_id}",
            json={"display_name": "Другий", "role": "coach", "is_active": True},
        )
        assert r.status_code == 200, r.text
        assert _waiting(admin_client) == []
        assert guest.get(f"/invite/{tokens[0]}").status_code == 410
        r = guest.post("/api/v1/invitations/accept", json={**body, "token": tokens[0]})
        assert r.status_code == 410 and r.json()["detail"]["state"] == "revoked"
        # Even a row that was not cancelled is refused when its author is gone.
        row = db.scalar(select(Invitation).where(Invitation.created_by == second_id))
        assert row is not None
        row.revoked_at = None
        db.commit()
        assert guest.get(f"/api/v1/invitations/{tokens[0]}").status_code == 410
        assert admin_client.delete(f"/api/v1/admin/users/{second_id}").status_code == 204
        assert db.scalar(select(User).where(User.username == "late")) is None

        # A member club switched off between the invitation and the acceptance is not
        # assigned.
        token = _invite(
            admin_client, role="coach", preset="viewer", options={"member_clubs": [south]}
        )["token"]
        closed = db.get(MemberClub, south)
        assert closed is not None
        closed.is_active = False
        db.commit()
        r = guest.post("/api/v1/invitations/accept", json={**body, "token": token})
        assert r.status_code == 201, r.text
        assert guest.get("/api/v1/athletes").json()["items"] == []
    assert seed.admin.username and ADMIN_PASSWORD


def test_the_token_stays_out_of_the_access_log() -> None:
    record = logging.LogRecord(
        "uvicorn.access",
        logging.INFO,
        "",
        0,
        '%s - "%s %s HTTP/%s" %d',
        ("127.0.0.1:5000", "GET", "/invite/SeCrEt-tok_en123?x=1", "1.1", 200),
        None,
    )
    assert MaskInviteToken().filter(record) is True
    line = record.getMessage()
    assert "SeCrEt" not in line and '"GET /invite/***?x=1 HTTP/1.1" 200' in line
    assert logging.getLogger("uvicorn.access").filters  # installed with the application


@pytest.mark.parametrize(
    ("path", "shown"),
    [
        ("/api/v1/invitations/SeCrEt-tok_en123", "/api/v1/invitations/***"),
        ("/api/v1/invitations/SeCrEt-tok_en123?x=1", "/api/v1/invitations/***?x=1"),
        # A token that begins like the route without one is still a token.
        ("/api/v1/invitations/acceptSeCrEt", "/api/v1/invitations/***"),
        ("/api/v1/invitations/accept", "/api/v1/invitations/accept"),
        ("/api/v1/invitations/accept?x=1", "/api/v1/invitations/accept?x=1"),
        ("/password/reset/SeCrEt-tok_en123", "/password/reset/***"),
        ("/sign-in/not-me/SeCrEt-tok_en123", "/sign-in/not-me/***"),
    ],
)
def test_the_token_stays_out_of_the_access_log_on_every_route(path: str, shown: str) -> None:
    record = logging.LogRecord(
        "uvicorn.access",
        logging.INFO,
        "",
        0,
        '%s - "%s %s HTTP/%s" %d',
        ("127.0.0.1:5000", "GET", path, "1.1", 200),
        None,
    )
    assert MaskInviteToken().filter(record) is True
    line = record.getMessage()
    assert "SeCrEt" not in line and f'"GET {shown} HTTP/1.1" 200' in line


def test_invite_link_address(tmp_path: Any) -> None:
    def request(base: str) -> Any:
        return SimpleNamespace(base_url=base)

    plain = make_settings(tmp_path)
    assert invite_link(request("http://localhost:8000/"), plain, "t") == (
        "http://localhost:8000/invite/t",
        True,
    )
    any_address = "0.0.0.0"  # noqa: S104 (a host name in a test, nothing binds to it)
    for host in ("127.0.0.1", "127.0.0.2", any_address, "[::1]", "LOCALHOST", "localhost."):
        assert invite_link(request(f"http://{host}:8000/"), plain, "t")[1] is True, host
    assert invite_link(request("http://192.168.1.10:8000/"), plain, "t") == (
        "http://192.168.1.10:8000/invite/t",
        False,
    )
    public = make_settings(tmp_path, public_url="https://club.example.com/")
    assert invite_link(request("http://localhost:8000/"), public, "t") == (
        "https://club.example.com/invite/t",
        False,
    )
