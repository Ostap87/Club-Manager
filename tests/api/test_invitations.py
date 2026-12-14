"""Invitations: an administrator's one-time link, the invited person's own account."""

from __future__ import annotations

from datetime import timedelta
from types import SimpleNamespace
from typing import Any

from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.db import utcnow
from app.core.invitations.router import invite_link
from app.core.models import AuditLog, Invitation, User
from tests.api.conftest_b import athlete, club
from tests.conftest import Seed, make_settings, page_csrf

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
        role="coach",
        display_name="Тарас",
        preset="coach",
        options={"member_clubs": [south, "no-such-club"]},
    )
    token = inv["token"]
    assert inv["url"] == f"http://testserver/invite/{token}" and inv["state"] == "pending"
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
        assert r.status_code == 303 and r.headers["location"] == "/"
        me = guest.get("/api/v1/auth/me").json()
        assert (me["username"], me["display_name"], me["role"]) == ("taras", "Тарас Новий", "coach")
        assert me["must_change_password"] is False
        # The preset and the member club chosen by the administrator are in force.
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
        data={"display_name": "Олена", "role": "admin", "preset": "coach"},
        follow_redirects=False,
    )
    assert r.status_code == 200 and "data-invite-link" in r.text
    url = r.text.split('id="invite-url" type="text" readonly value="')[1].split('"')[0]
    token = url.rsplit("/", 1)[1]
    assert url.startswith("http://testserver/invite/") and len(token) > 40
    assert "localhost" not in r.text.split("data-invite-link")[1].split("</section>")[0]
    row = db.scalar(select(Invitation))
    assert row is not None and (row.role, row.preset, row.options) == ("admin", None, {})
    page = admin_client.get("/admin/users").text
    assert 'data-invitation="pending"' in page and "Олена" in page and token not in page

    # A new link from the list, then the JSON API of the invited person.
    r = admin_client.post(f"/admin/invitations/{row.id}/renew", follow_redirects=False)
    assert r.status_code == 200 and "data-invite-link" in r.text and token not in r.text
    token = r.text.split('id="invite-url" type="text" readonly value="')[1].split('"')[0]
    token = token.rsplit("/", 1)[1]
    with TestClient(app) as guest:
        body = {"token": token, "username": "olena", "display_name": "Олена", "password": "x"}
        r = guest.post("/api/v1/invitations/accept", json=body)
        assert r.status_code == 422 and "password" in r.json()["detail"]["errors"]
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
        assert r.status_code == 410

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
    assert db.scalar(select(User).where(User.username == "second")) is None
    assert _waiting(admin_client)[0]["state"] == "pending"


def test_invite_link_address(tmp_path: Any) -> None:
    def request(base: str) -> Any:
        return SimpleNamespace(base_url=base)

    plain = make_settings(tmp_path)
    assert invite_link(request("http://localhost:8000/"), plain, "t") == (
        "http://localhost:8000/invite/t",
        True,
    )
    assert invite_link(request("http://127.0.0.1:8000/"), plain, "t")[1] is True
    assert invite_link(request("http://192.168.1.10:8000/"), plain, "t") == (
        "http://192.168.1.10:8000/invite/t",
        False,
    )
    public = make_settings(tmp_path, public_url="https://club.example.com/")
    assert invite_link(request("http://localhost:8000/"), public, "t") == (
        "https://club.example.com/invite/t",
        False,
    )
