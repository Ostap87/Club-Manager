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
from app.core.models import AuditLog, Club, Invitation, Role, UserClub
from app.core.rbac.appoint import MAX_ACTIVE_INVITES, TOO_MANY_INVITES, appointable_resources
from app.core.rbac.defaults import load_rights
from app.modules.notifications.appointees_notice import KIND
from app.modules.notifications.models import NotificationPref
from tests.api.conftest_b import disable_module
from tests.api.test_coach_appoint import (
    PASSWORD,
    TEAM,
    _accept,
    _appoint,
    _invite,
    _signed_in,
    _staff,
)
from tests.api.test_notifications import _deliveries
from tests.api.test_notifications_send_checks import _dispatch, _inbox
from tests.conftest import Seed, add_user, page_csrf

TOO_MANY_TEXT = "Досягнуто ліміту активних запрошень"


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


def _levels(db: Session, seed: Seed, user_id: str) -> dict[str, int]:
    db.expire_all()
    rights = load_rights(db, seed.club.id, user_id)
    assert rights is not None
    return {r.key: rights.level(r.key).rank for r in appointable_resources()}


def test_an_administrator_brought_down_takes_no_team_along(
    app: FastAPI, admin_client: TestClient, db: Session, seed: Seed
) -> None:
    plain = _plain_admin(app, db, seed)
    plain_id = plain.get("/api/v1/auth/me").json()["id"]
    body = {"display_name": "Made", "role": "assistant", "password": PASSWORD}
    r = plain.post("/api/v1/admin/users", json={**body, "username": "made"})
    assert r.status_code == 201, r.text
    made_id = r.json()["id"]
    for key, rank in _levels(db, seed, made_id).items():
        if rank < 3:
            data = {"user_id": made_id, "resource": key, "level": "write"}
            admin_client.put("/api/v1/admin/permissions", json=data)  # where supported
    before = _levels(db, seed, made_id)

    r = admin_client.patch(
        f"/api/v1/admin/users/{plain_id}",
        json={"display_name": "Plainadmin", "club_role": "assistant", "is_active": True},
    )
    assert r.status_code == 200, r.text
    db.expire_all()
    membership = db.get(UserClub, (made_id, seed.club.id))
    assert membership is not None and membership.appointed_by is None
    # His own levels are below the helper's, yet nothing was lowered.
    assert any(v < before[k] for k, v in _levels(db, seed, plain_id).items())
    assert _levels(db, seed, made_id) == before
    rows = {u["id"]: u for u in admin_client.get("/api/v1/admin/users").json()}
    assert "appointed_by" not in rows[made_id]
    head = _signed_in(app, "plainadmin")
    assert head.get(f"{TEAM}/{made_id}/permissions").status_code in (403, 404)
    assert head.delete(f"{TEAM}/{made_id}").status_code in (403, 404)
    (entry,) = db.scalars(select(AuditLog).where(AuditLog.action == "appointees_released"))
    assert entry.entity_id == plain_id and entry.changes == {"appointees": [made_id]}


def test_a_coach_with_the_administrators_powers_keeps_his_own_team(
    app: FastAPI, admin_client: TestClient, db: Session, seed: Seed
) -> None:
    deputy_id, deputy = _staff(app, admin_client, db, "deputy", "head_coach")
    helper_id, _helper = _appoint(app, deputy, "assistant", "helper")
    r = admin_client.put(f"/api/v1/admin/admin-rights/people/{deputy_id}", json={"enabled": True})
    assert r.status_code == 204, r.text
    # On the administrator's path he is named as nobody's appointer.
    deputy = _signed_in(app, "deputy")
    body = {"username": "made", "display_name": "Made", "role": "assistant"}
    r = deputy.post("/api/v1/admin/users", json={**body, "password": PASSWORD})
    assert r.status_code == 201, r.text
    made_id = r.json()["id"]
    assert "appointed_by" not in r.json()
    r = deputy.post("/api/v1/admin/invitations", json={"role": "assistant"})
    assert r.status_code == 201, r.text
    invited_id, _invited = _accept(app, r.json()["url"], "invited")
    db.expire_all()
    for user_id in (made_id, invited_id):
        membership = db.get(UserClub, (user_id, seed.club.id))
        assert membership is not None and membership.appointed_by is None

    r = admin_client.put(f"/api/v1/admin/admin-rights/people/{deputy_id}", json={"enabled": False})
    assert r.status_code == 204, r.text
    db.expire_all()
    membership = db.get(UserClub, (helper_id, seed.club.id))
    assert membership is not None and membership.appointed_by == deputy_id
    assert db.scalars(select(AuditLog).where(AuditLog.action == "appointees_released")).all() == []
    deputy = _signed_in(app, "deputy")
    team = {p["id"] for p in deputy.get(TEAM).json()["people"]}
    assert helper_id in team and made_id not in team and invited_id not in team
    assert deputy.get(f"{TEAM}/{helper_id}/permissions").status_code == 200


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


# ---- edge cases (QA) ------------------------------------------------------------------


def test_only_the_invitations_that_still_work_take_a_place(
    app: FastAPI, admin_client: TestClient, db: Session
) -> None:
    head_id, head = _staff(app, admin_client, db, "head", "head_coach")
    made = [_invite(head, "coach") for _ in range(MAX_ACTIVE_INVITES)]
    _invite(head, "assistant", expect=422)
    # An accepted one frees a place.
    accepted = db.get(Invitation, made[0]["id"])
    assert accepted is not None
    accepted.accepted_at = utcnow()
    db.commit()
    _invite(head, "assistant")
    _invite(head, "assistant", expect=422)
    # Made a coach, he can neither use nor revoke his coach invitations: they take no
    # place, and he invites his assistants again.
    _patch(admin_client, head_id, club_role="coach")
    head = _signed_in(app, "head")
    _invite(head, "assistant")


def test_another_club_is_its_own(
    app: FastAPI, admin_client: TestClient, db: Session, seed: Seed
) -> None:
    plain = _plain_admin(app, db, seed)
    plain_id = plain.get("/api/v1/auth/me").json()["id"]
    _head_id, _head, coach_id, helper_id = _team(app, admin_client, db)
    other = Club(name="Club B", slug="club-b")
    db.add(other)
    db.flush()
    admin_b = add_user(db, other, "admin_b", PASSWORD, Role.ADMIN)
    helper_b = add_user(db, other, "helper_b", PASSWORD, Role.COACH)
    kept = add_user(db, other, "kept_b", PASSWORD, Role.COACH)
    db.add(UserClub(user_id=coach_id, club_id=other.id, role=Role.COACH.value))
    db.add(UserClub(user_id=plain_id, club_id=other.id, role=Role.COACH.value))
    for uid, by in ((helper_b.id, coach_id), (kept.id, plain_id)):
        m = db.get(UserClub, (uid, other.id))
        assert m is not None
        m.appointed_by = by
    db.commit()

    # An administrator brought down in this club keeps what he appointed in the other.
    made = plain.post(
        "/api/v1/admin/users",
        json={
            "username": "made",
            "display_name": "Made",
            "role": "assistant",
            "password": PASSWORD,
        },
    ).json()["id"]
    _patch(admin_client, plain_id, club_role="coach")
    db.expire_all()
    assert db.get(UserClub, (made, seed.club.id)).appointed_by is None  # type: ignore[union-attr]
    assert db.get(UserClub, (kept.id, other.id)).appointed_by == plain_id  # type: ignore[union-attr]

    # Switched off here, he is off there too: each club is told of its own helpers.
    _patch(admin_client, coach_id, is_active=False)
    here = _deliveries(db, kind=KIND, club_id=seed.club.id)
    there = _deliveries(db, kind=KIND, club_id=other.id)
    assert {d.recipient_user_id for d in here} == {seed.admin.id}
    assert all("Third" in d.body and "Helper_B" not in d.body for d in here)
    assert [d.recipient_user_id for d in there] == [admin_b.id]
    assert "Helper_B" in there[0].body and "Third" not in there[0].body
    assert helper_id


def test_told_once_and_not_of_helpers_gone(
    app: FastAPI, admin_client: TestClient, db: Session, seed: Seed
) -> None:
    head_id, _head, coach_id, helper_id = _team(app, admin_client, db)
    _patch(admin_client, coach_id, is_active=False)
    assert len(_deliveries(db, kind=KIND)) == 1
    # Already off: deleted or demoted later, nobody is told again.
    _patch(admin_client, coach_id, is_active=False, club_role="assistant")
    assert admin_client.delete(f"/api/v1/admin/users/{coach_id}").status_code == 204
    assert len(_deliveries(db, kind=KIND)) == 1

    # A helper deleted is not one to review: the head coach's only one is gone.
    assert admin_client.delete(f"/api/v1/admin/users/{helper_id}").status_code == 204
    _patch(admin_client, head_id, is_active=False)
    assert len(_deliveries(db, kind=KIND)) == 1


def test_nobody_told_with_the_module_off_or_the_in_app_channel_off(
    app: FastAPI, admin_client: TestClient, db: Session, seed: Seed
) -> None:
    plain = _plain_admin(app, db, seed)
    plain_id = plain.get("/api/v1/auth/me").json()["id"]
    head_id, _head, coach_id, _helper_id = _team(app, admin_client, db)
    db.add(NotificationPref(user_id=plain_id, club_id=seed.club.id, channels=["email"]))
    db.commit()
    _patch(admin_client, coach_id, is_active=False)
    assert [d.recipient_user_id for d in _deliveries(db, kind=KIND)] == [seed.admin.id]

    disable_module(admin_client, "notifications")
    _patch(admin_client, head_id, is_active=False)
    assert len(_deliveries(db, kind=KIND)) == 1


def test_a_coach_cannot_create_accounts_nor_use_the_team_of_another(
    app: FastAPI, admin_client: TestClient, db: Session
) -> None:
    _head_id, head, coach_id, helper_id = _team(app, admin_client, db)
    body = {"username": "x1", "display_name": "X", "role": "assistant", "password": PASSWORD}
    assert head.post("/api/v1/admin/users", json=body).status_code == 403
    # The head coach does not manage his coach's assistant.
    assert head.delete(f"{TEAM}/{helper_id}").status_code == 403
    assert coach_id
