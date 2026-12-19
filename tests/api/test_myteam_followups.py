"""Follow-ups of «Моя команда» (roles.md §9.1): the administrator who creates an account
is its appointer; a coach has a limited number of invitations waiting; when a coach
leaves, his helpers stay and the club's administrators are told to review them."""

from __future__ import annotations

from datetime import timedelta

from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.db import utcnow
from app.core.models import Invitation, Role, UserClub
from app.core.rbac.appoint import MAX_ACTIVE_INVITES, TOO_MANY_INVITES
from app.modules.notifications.appointees_notice import KIND
from tests.api.test_coach_appoint import PASSWORD, TEAM, _appoint, _invite, _signed_in, _staff
from tests.api.test_notifications import _deliveries
from tests.api.test_notifications_send_checks import _dispatch, _inbox
from tests.conftest import Seed, add_user, page_csrf

TOO_MANY_TEXT = "найбільша дозволена кількість запрошень"


def _plain_admin(app: FastAPI, db: Session, seed: Seed, username: str = "plainadmin") -> TestClient:
    add_user(db, seed.club, username, PASSWORD, Role.ADMIN)
    return _signed_in(app, username)


# ---- 4: the administrator is the appointer --------------------------------------------


def test_an_account_the_administrator_creates_names_him_as_the_appointer(
    app: FastAPI, admin_client: TestClient, db: Session, seed: Seed
) -> None:
    plain = _plain_admin(app, db, seed)
    plain_id = plain.get("/api/v1/auth/me").json()["id"]
    body = {"display_name": "Made", "role": "coach", "password": PASSWORD}
    r = plain.post("/api/v1/admin/users", json={**body, "username": "made"})
    assert r.status_code == 201, r.text
    made_id = r.json()["id"]
    assert r.json()["appointed_by"] == plain_id
    membership = db.get(UserClub, (made_id, seed.club.id))
    assert membership is not None and membership.appointed_by == plain_id

    # The super-administrator is recorded too, and named to nobody else.
    r = admin_client.post("/api/v1/admin/users", json={**body, "username": "bysuper"})
    assert r.status_code == 201, r.text
    by_super = r.json()["id"]
    assert r.json()["appointed_by"] == seed.admin.id
    db.expire_all()
    membership = db.get(UserClub, (by_super, seed.club.id))
    assert membership is not None and membership.appointed_by == seed.admin.id
    other = _plain_admin(app, db, seed, "otheradmin")
    rows = {u["id"]: u for u in other.get("/api/v1/admin/users").json()}
    assert rows[made_id]["appointed_by"] == plain_id
    assert "appointed_by" not in rows[by_super] and "appointed_by_name" not in rows[by_super]


# ---- 5: the limit of the invitations waiting ------------------------------------------


def test_a_coach_has_a_limited_number_of_invitations_waiting(
    app: FastAPI, admin_client: TestClient, db: Session
) -> None:
    _hid, head = _staff(app, admin_client, db, "head", "head_coach")
    made = [_invite(head, "assistant") for _ in range(MAX_ACTIVE_INVITES)]
    r = head.post(f"{TEAM}/invitations", json={"role": "assistant"})
    assert r.status_code == 422, r.text
    assert r.json()["errors"] == {"_": TOO_MANY_INVITES}

    # The page says why, in Ukrainian.
    r = head.post(
        "/my-team/invite",
        data={"csrf_token": page_csrf(head, "/my-team"), "role": "assistant"},
        follow_redirects=False,
    )
    assert r.status_code == 422 and TOO_MANY_TEXT in r.text

    # A revoked one and an expired one free a place; renewing the expired one takes it.
    assert head.delete(f"{TEAM}/invitations/{made[0]['id']}").status_code == 204
    _invite(head, "assistant")
    old = db.get(Invitation, made[1]["id"])
    assert old is not None
    old.expires_at = utcnow() - timedelta(hours=1)
    db.commit()
    fresh = _invite(head, "assistant")
    r = head.post(f"{TEAM}/invitations/{made[1]['id']}/renew")
    assert r.status_code == 422 and r.json()["errors"] == {"_": TOO_MANY_INVITES}
    r = head.post(
        f"/my-team/invitations/{made[1]['id']}/renew",
        data={"csrf_token": page_csrf(head, "/my-team")},
    )
    assert r.status_code == 200 and TOO_MANY_TEXT in r.text
    # A waiting one renewed stays one: no limit there.
    assert head.post(f"{TEAM}/invitations/{fresh['id']}/renew").status_code == 201


def test_the_administrator_is_not_limited(admin_client: TestClient, db: Session) -> None:
    for _ in range(MAX_ACTIVE_INVITES + 1):
        r = admin_client.post("/api/v1/admin/invitations", json={"role": "assistant"})
        assert r.status_code == 201, r.text
    waiting = db.scalars(select(Invitation).where(Invitation.accepted_at.is_(None))).all()
    assert len(waiting) == MAX_ACTIVE_INVITES + 1


# ---- 6: the administrators review the helpers of a coach who left ----------------------


def _team(app: FastAPI, admin: TestClient, db: Session) -> tuple[str, TestClient, str, str]:
    """A head coach (made by the administrator) with a coach "second" whose assistant is
    "third"."""
    head_id, head = _staff(app, admin, db, "head", "head_coach")
    coach_id, coach = _appoint(app, head, "coach", "second")
    helper_id, _helper = _appoint(app, coach, "assistant", "third")
    return head_id, head, coach_id, helper_id


def _patch(admin: TestClient, user_id: str, **body: object) -> None:
    row = next(u for u in admin.get("/api/v1/admin/users").json() if u["id"] == user_id)
    data = {"display_name": row["display_name"], "is_active": True, **body}
    r = admin.patch(f"/api/v1/admin/users/{user_id}", json=data)
    assert r.status_code == 200, r.text


def test_the_administrators_are_told_when_a_coach_is_switched_off(
    app: FastAPI, admin_client: TestClient, db: Session, seed: Seed
) -> None:
    plain = _plain_admin(app, db, seed)
    plain_id = plain.get("/api/v1/auth/me").json()["id"]
    head_id, _head, coach_id, helper_id = _team(app, admin_client, db)
    _patch(admin_client, coach_id, is_active=False)

    queued = _deliveries(db, kind=KIND)
    assert sorted(d.recipient_user_id or "" for d in queued) == sorted([seed.admin.id, plain_id])
    assert {d.channel for d in queued} == {"in_app"}
    assert all((d.link or "").endswith("/admin/users") for d in queued)
    assert _dispatch(db)["sent"] == 2
    (notice,) = _inbox(db, plain_id, KIND)
    assert notice.title == "Перегляньте помічників тренера"
    assert "Second" in notice.body and "вимкнено" in notice.body and "Third" in notice.body
    # The helper stays active; the coaches are not told.
    users = {u["id"]: u for u in admin_client.get("/api/v1/admin/users").json()}
    assert users[helper_id]["is_active"] is True
    assert _inbox(db, head_id, KIND) == [] and _inbox(db, helper_id, KIND) == []


def test_demoted_deleted_or_removed_and_nothing_without_helpers(
    app: FastAPI, admin_client: TestClient, db: Session, seed: Seed
) -> None:
    head_id, _head, coach_id, _helper_id = _team(app, admin_client, db)
    # A coach without helpers: nothing to review.
    lone_id, _lone = _staff(app, admin_client, db, "lone", "coach")
    _patch(admin_client, lone_id, is_active=False)
    assert _deliveries(db, kind=KIND) == []
    # A raise is no demotion.
    _patch(admin_client, coach_id, club_role="head_coach")
    assert _deliveries(db, kind=KIND) == []

    _patch(admin_client, head_id, club_role="assistant")
    assert _dispatch(db)["sent"] == 1
    (demoted,) = _inbox(db, seed.admin.id, KIND)
    assert "Head" in demoted.body and "переведено на нижчу роль" in demoted.body
    assert "Second" in demoted.body

    r = admin_client.delete(f"/api/v1/admin/users/{coach_id}")
    assert r.status_code == 204, r.text
    assert _dispatch(db)["sent"] == 1
    bodies = [n.body for n in _inbox(db, seed.admin.id, KIND)]
    assert any("видалено" in b and "Third" in b for b in bodies)


def test_the_head_coach_removes_his_coach_and_the_administrators_are_told(
    app: FastAPI, admin_client: TestClient, db: Session, seed: Seed
) -> None:
    _head_id, head, coach_id, _helper_id = _team(app, admin_client, db)
    assert head.delete(f"{TEAM}/{coach_id}").status_code == 200
    assert _dispatch(db)["sent"] == 1
    (notice,) = _inbox(db, seed.admin.id, KIND)
    assert "виведено з клубу" in notice.body and "Third" in notice.body


def test_the_super_administrator_is_never_listed_to_another_administrator(
    app: FastAPI, admin_client: TestClient, db: Session, seed: Seed
) -> None:
    plain = _plain_admin(app, db, seed)
    plain_id = plain.get("/api/v1/auth/me").json()["id"]
    _head_id, _head, coach_id, _helper_id = _team(app, admin_client, db)
    # The super-administrator among the coach's appointees (only he may see that).
    membership = db.get(UserClub, (seed.admin.id, seed.club.id))
    assert membership is not None
    membership.appointed_by = coach_id
    db.commit()
    _patch(admin_client, coach_id, is_active=False)
    assert _dispatch(db)["sent"] == 2
    (to_plain,) = _inbox(db, plain_id, KIND)
    (to_super,) = _inbox(db, seed.admin.id, KIND)
    assert "Third" in to_plain.body and "Admin" not in to_plain.body
    assert "Third" in to_super.body and "Admin" in to_super.body
