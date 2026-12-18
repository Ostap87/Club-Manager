"""A coach appoints his own helpers (owner's decision Q2-6): a head coach invites coaches
and assistants, a coach assistants; their rights are never wider than the appointer's own
and the role's default; he manages only the people he appointed; removal is soft."""

from __future__ import annotations

import sqlite3
from datetime import datetime
from pathlib import Path
from typing import Any

from alembic import command
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core import migrate
from app.core.models import AuditLog, Club, Invitation, PermissionGrant, Role, User, UserClub
from tests.conftest import Seed, add_user, make_settings, page_csrf, web_login

PASSWORD = "Long-Enough-Pass-2026"
TEAM = "/api/v1/my-team"


def _user(admin: TestClient, username: str, role: str) -> str:
    body = {"username": username, "display_name": username.title(), "role": role}
    r = admin.post("/api/v1/admin/users", json={**body, "password": PASSWORD})
    assert r.status_code == 201, r.text
    return str(r.json()["id"])


def _signed_in(app: FastAPI, username: str) -> TestClient:
    c = TestClient(app)
    web_login(c, username, PASSWORD)
    return c


def _staff(
    app: FastAPI, admin: TestClient, db: Session, username: str, role: str
) -> tuple[str, TestClient]:
    user_id = _user(admin, username, role)
    made = db.get(User, user_id)
    assert made is not None
    made.must_change_password = False
    db.commit()
    return user_id, _signed_in(app, username)


def _invite(c: TestClient, role: str, expect: int = 201) -> dict[str, Any]:
    r = c.post(f"{TEAM}/invitations", json={"role": role, "display_name": role.title()})
    assert r.status_code == expect, r.text
    return dict(r.json())


def _accept(app: FastAPI, url: str, username: str) -> tuple[str, TestClient]:
    token = url.rsplit("/", 1)[1]
    with TestClient(app) as guest:
        body = {
            "token": token,
            "username": username,
            "display_name": username.title(),
            "password": PASSWORD,
        }
        r = guest.post("/api/v1/invitations/accept", json=body)
        assert r.status_code in (200, 201), r.text
    c = _signed_in(app, username)
    return str(c.get("/api/v1/auth/me").json()["id"]), c


def _appoint(app: FastAPI, c: TestClient, role: str, username: str) -> tuple[str, TestClient]:
    return _accept(app, _invite(c, role)["url"], username)


def _levels(c: TestClient, user_id: str) -> dict[str, dict[str, Any]]:
    r = c.get(f"{TEAM}/{user_id}/permissions")
    assert r.status_code == 200, r.text
    return {row["resource"]: row for row in r.json()}


def _set(admin: TestClient, user_id: str, resource: str, level: str) -> None:
    r = admin.put(
        "/api/v1/admin/permissions", json={"user_id": user_id, "resource": resource, "level": level}
    )
    assert r.status_code in (200, 204), r.text


RANK = {"none": 0, "read": 1, "propose": 2, "write": 3}


def test_head_coach_appoints_a_coach_whose_rights_are_clamped(
    app: FastAPI, admin_client: TestClient, db: Session, seed: Seed
) -> None:
    head_id, head = _staff(app, admin_client, db, "head", "head_coach")
    # The head coach sees only what he is given: the appointee never gets more.
    _set(admin_client, head_id, "athlete.core", "read")
    assert 'href="/my-team"' in head.get("/").text
    assert _invite(head, "coach")["role"] == "coach"
    assert [i["role"] for i in head.get(TEAM).json()["invitations"]] == ["coach"]
    created = db.scalars(
        select(AuditLog).where(AuditLog.entity_type == "invitation", AuditLog.actor_id == head_id)
    ).all()
    assert created, "the coach's invitation is in the audit log under his name"

    url = head.get(TEAM).json()["invitations"]  # the link is not shown again
    assert all("url" not in i for i in url)
    coach_id, coach = _appoint(app, head, "assistant", "helper")
    db.expire_all()
    membership = db.get(UserClub, (coach_id, seed.club.id))
    assert membership is not None and membership.appointed_by == head_id
    assert membership.club_role == "assistant" and not membership.admin_rights
    assert RANK[coach.get("/api/v1/auth/me").json()["permissions"]["athlete.core"]] <= 1

    team = head.get(TEAM).json()
    assert team["roles"] == ["coach", "assistant"] and team["can_manage"] is True
    assert [(p["id"], p["manageable"]) for p in team["people"]] == [(coach_id, True)]
    levels = _levels(head, coach_id)
    assert all(RANK[row["level"]] <= RANK[row["cap"]] for row in levels.values())
    assert RANK[levels["athlete.core"]["cap"]] <= 1

    # Narrowing: allowed, audited under the head coach's name, the grant is his.
    r = head.put(
        f"{TEAM}/{coach_id}/permissions", json={"resource": "athlete.core", "level": "none"}
    )
    assert r.status_code == 200 and r.json()["level"] == "none", r.text
    grant = db.scalar(
        select(PermissionGrant).where(
            PermissionGrant.user_id == coach_id, PermissionGrant.resource == "athlete.core"
        )
    )
    assert grant is not None and grant.level == "none" and grant.updated_by == head_id
    assert db.scalars(
        select(AuditLog).where(
            AuditLog.entity_type == "permission_grant", AuditLog.actor_id == head_id
        )
    ).all()
    # The web page lists him; the rights page has the narrowed level.
    page = head.get("/my-team")
    assert page.status_code == 200 and "Helper" in page.text and "data-confirm-title" in page.text
    assert head.get(f"/my-team/{coach_id}").status_code == 200

    # The administrator sees who appointed whom.
    rows = {u["id"]: u for u in admin_client.get("/api/v1/admin/users").json()}
    assert rows[coach_id]["appointed_by"] == head_id
    assert rows[coach_id]["appointed_by_name"] == "Head"
    assert "Запросив до клубу" in admin_client.get("/admin/users").text


def test_head_coach_appoints_a_coach_and_the_coach_an_assistant(
    app: FastAPI, admin_client: TestClient, db: Session, seed: Seed
) -> None:
    _head_id, head = _staff(app, admin_client, db, "head", "head_coach")
    coach_id, coach = _appoint(app, head, "coach", "second")
    assert coach.get("/api/v1/auth/me").json()["club_role"] == "coach"
    assert coach.get(TEAM).json()["roles"] == ["assistant"]
    helper_id, _helper = _appoint(app, coach, "assistant", "third")
    db.expire_all()
    membership = db.get(UserClub, (helper_id, seed.club.id))
    assert membership is not None and membership.appointed_by == coach_id
    # The head coach does not manage the coach's assistant.
    assert head.get(f"{TEAM}/{helper_id}/permissions").status_code == 403


def test_what_is_refused_by_role(app: FastAPI, admin_client: TestClient, db: Session) -> None:
    _id, assistant = _staff(app, admin_client, db, "asst", "assistant")
    assert assistant.get(TEAM).status_code == 403
    _invite(assistant, "assistant", expect=403)
    assert 'href="/my-team"' not in assistant.get("/").text
    assert assistant.get("/my-team", follow_redirects=False).status_code == 403

    _cid, coach = _staff(app, admin_client, db, "plain", "coach")
    for role in ("coach", "head_coach", "admin"):
        _invite(coach, role, expect=403)
    _invite(coach, "parent", expect=422)
    _invite(coach, "nobody", expect=422)
    # A forged web form gets the same answer.
    r = coach.post(
        "/my-team/invite",
        data={"csrf_token": page_csrf(coach, "/my-team"), "role": "head_coach"},
        follow_redirects=False,
    )
    assert r.status_code == 403
    _hid, head = _staff(app, admin_client, db, "head", "head_coach")
    _invite(head, "head_coach", expect=403)
    _invite(head, "admin", expect=403)
    assert db.scalars(select(UserClub).where(UserClub.admin_rights.is_(True))).all() == []
    # The administrator uses the users page, not this one.
    assert admin_client.get(TEAM).status_code == 403


def test_no_level_wider_than_the_coachs_own_or_the_roles(
    app: FastAPI, admin_client: TestClient, db: Session
) -> None:
    coach_id, coach = _staff(app, admin_client, db, "plain", "coach")
    helper_id, _helper = _appoint(app, coach, "assistant", "helper")
    # The role's default is the cap: an assistant appoints nobody.
    assert _levels(coach, helper_id)["staff.appoint"]["cap"] == "none"
    r = coach.put(
        f"{TEAM}/{helper_id}/permissions", json={"resource": "staff.appoint", "level": "write"}
    )
    assert r.status_code == 403 and r.json()["message"] == "myteam.error.too_wide"

    # The coach's own level is the cap too: narrowed by the administrator after the fact.
    level = _levels(coach, helper_id)["athlete.core"]["level"]
    assert RANK[level] >= 1
    _set(admin_client, coach_id, "athlete.core", "none")
    r = coach.put(
        f"{TEAM}/{helper_id}/permissions", json={"resource": "athlete.core", "level": "none"}
    )
    assert r.status_code == 200
    r = coach.put(
        f"{TEAM}/{helper_id}/permissions", json={"resource": "athlete.core", "level": level}
    )
    assert r.status_code == 403
    r = coach.post(
        f"/my-team/{helper_id}/permissions",
        data={"csrf_token": page_csrf(coach, f"/my-team/{helper_id}"), "level_athlete.core": level},
        follow_redirects=False,
    )
    assert r.status_code == 403
    assert _levels(coach, helper_id)["athlete.core"]["level"] == "none"
    # Nonsense: 422.
    r = coach.put(
        f"{TEAM}/{helper_id}/permissions", json={"resource": "athlete.core", "level": "x"}
    )
    assert r.status_code == 422
    r = coach.put(f"{TEAM}/{helper_id}/permissions", json={"resource": "nope", "level": "read"})
    assert r.status_code == 422
    db.expire_all()
    membership = db.scalar(select(UserClub).where(UserClub.user_id == helper_id))
    assert membership is not None and not membership.admin_rights


def test_only_ones_own_appointees_in_ones_own_club(
    app: FastAPI, admin_client: TestClient, db: Session, seed: Seed
) -> None:
    head_id, head = _staff(app, admin_client, db, "head", "head_coach")
    _other_id, other = _staff(app, admin_client, db, "other", "head_coach")
    theirs, _c = _appoint(app, other, "assistant", "theirs")
    # Invited by the administrator.
    r = admin_client.post("/api/v1/admin/invitations", json={"role": "assistant"})
    assert r.status_code == 201, r.text
    admins, _a = _accept(app, r.json()["url"], "admins")
    db.expire_all()
    assert db.get(UserClub, (admins, seed.club.id)).appointed_by == seed.admin.id  # type: ignore[union-attr]
    # Another club, whatever the mark says.
    far = Club(name="Far", slug="far")
    db.add(far)
    db.flush()
    stranger = User(username="stranger", display_name="Stranger", password_hash="x")
    db.add(stranger)
    db.flush()
    db.add(UserClub(user_id=stranger.id, club_id=far.id, role="coach", appointed_by=head_id))
    db.commit()

    for user_id in (theirs, admins):
        assert head.get(f"{TEAM}/{user_id}/permissions").status_code == 403
        r = head.put(
            f"{TEAM}/{user_id}/permissions", json={"resource": "athlete.core", "level": "none"}
        )
        assert r.status_code == 403
        assert head.delete(f"{TEAM}/{user_id}").status_code == 403
        assert head.get(f"/my-team/{user_id}").status_code == 403
    assert head.get(f"{TEAM}/{stranger.id}/permissions").status_code == 404
    assert head.delete(f"{TEAM}/{stranger.id}").status_code == 404
    assert head.get(TEAM).json()["people"] == []
    # Nor are other people's invitations his to renew or revoke.
    inv = _invite(other, "assistant")
    assert head.delete(f"{TEAM}/invitations/{inv['id']}").status_code == 404
    assert head.post(f"{TEAM}/invitations/{inv['id']}/renew").status_code == 404


def test_removal_is_soft_and_audited(
    app: FastAPI, admin_client: TestClient, db: Session, seed: Seed
) -> None:
    head_id, head = _staff(app, admin_client, db, "head", "head_coach")
    coach_id, coach = _appoint(app, head, "coach", "second")
    pending = _invite(coach, "assistant")  # the coach's own unused link stops working
    r = head.delete(f"{TEAM}/{coach_id}")
    assert r.status_code == 200 and r.json() == {"id": coach_id, "is_active": False}
    db.expire_all()
    user = db.get(User, coach_id)
    assert user is not None and user.deleted_at is None and not user.is_active
    assert db.get(UserClub, (coach_id, seed.club.id)) is not None
    assert coach.get("/api/v1/auth/me").status_code == 401  # the sessions ended
    assert TestClient(app).get(
        f"/api/v1/invitations/{pending['url'].rsplit('/', 1)[1]}"
    ).status_code in (
        404,
        410,
    )
    removed = db.scalars(select(AuditLog).where(AuditLog.action == "staff_removed")).all()
    assert [(a.entity_id, a.actor_id) for a in removed] == [(coach_id, head_id)]
    changed = db.scalars(
        select(AuditLog).where(
            AuditLog.entity_type == "user",
            AuditLog.entity_id == coach_id,
            AuditLog.actor_id == head_id,
        )
    ).all()
    assert any("is_active" in (a.changes or {}) for a in changed)
    # Shown as switched off; the web form does the same for another one.
    assert head.get(TEAM).json()["people"][0]["is_active"] is False
    helper_id, _h = _appoint(app, head, "assistant", "third")
    r = head.post(
        f"/my-team/{helper_id}/remove",
        data={"csrf_token": page_csrf(head, "/my-team")},
        follow_redirects=False,
    )
    assert r.status_code == 303
    db.expire_all()
    assert db.get(User, helper_id).is_active is False  # type: ignore[union-attr]


def test_the_administrator_switches_it_off(
    app: FastAPI, admin_client: TestClient, db: Session
) -> None:
    head_id, head = _staff(app, admin_client, db, "head", "head_coach")
    _set(admin_client, head_id, "staff.appoint", "read")
    assert head.get(TEAM).json()["can_manage"] is False
    _invite(head, "assistant", expect=403)
    assert "data-team-invite" not in head.get("/my-team").text
    _set(admin_client, head_id, "staff.appoint", "none")
    assert head.get(TEAM).status_code == 403
    assert head.get("/my-team").status_code == 403
    assert 'href="/my-team"' not in head.get("/").text


def _row(c: sqlite3.Connection, table: str, **values: Any) -> None:
    """A row with the given values and a filler for every other required column."""
    for _cid, name, kind, notnull, default, _pk in c.execute(f'PRAGMA table_info("{table}")'):
        if name in values or not notnull or default is not None:
            continue
        kind = str(kind).upper()
        if "INT" in kind or "BOOL" in kind:
            values[name] = 0
        elif "DATE" in kind or "TIME" in kind:
            values[name] = "2026-12-01 10:00:00"
        elif "JSON" in kind:
            values[name] = "{}"
        else:
            values[name] = f"{table[:3]}-{name}"[:26]
    cols = ", ".join(f'"{k}"' for k in values)
    marks = ", ".join("?" for _ in values)
    c.execute(f'INSERT INTO "{table}" ({cols}) VALUES ({marks})', list(values.values()))  # noqa: S608


def test_migration_fills_who_appointed_from_the_invitations(tmp_path: Path) -> None:
    settings = make_settings(tmp_path)
    settings.ensure_dirs()
    cfg = migrate.alembic_config(settings)
    cfg.attributes["no_logging"] = True
    path = Path(str(cfg.get_main_option("sqlalchemy.url")).removeprefix("sqlite:///"))
    command.upgrade(cfg, "heads")
    command.downgrade(cfg, "core@core_0013")
    with sqlite3.connect(path) as c:
        assert "appointed_by" not in {r[1] for r in c.execute('PRAGMA table_info("user_club")')}
        _row(c, "club", id="C1", name="Club", slug="club")
        for uid in ("U_HEAD", "U_NEW", "U_OLD", "U_KID"):
            _row(c, "user", id=uid, username=uid.lower(), display_name=uid)
        _row(c, "user_club", user_id="U_HEAD", club_id="C1", role="coach", club_role="coach")
        _row(c, "user_club", user_id="U_NEW", club_id="C1", role="coach", club_role="coach")
        _row(c, "user_club", user_id="U_OLD", club_id="C1", role="coach", club_role="coach")
        _row(c, "user_club", user_id="U_KID", club_id="C1", role="athlete", club_role="athlete")
        _row(
            c,
            "invitation",
            id="I1",
            club_id="C1",
            role="coach",
            club_role="coach",
            token_hash="h1",
            created_by="U_HEAD",
            accepted_user_id="U_NEW",
        )
        _row(
            c,
            "invitation",
            id="I2",
            club_id="C1",
            role="athlete",
            club_role="athlete",
            token_hash="h2",
            created_by="U_HEAD",
            accepted_user_id="U_KID",
        )
    command.upgrade(cfg, "heads")
    with sqlite3.connect(path) as c:
        got = dict(c.execute("SELECT user_id, appointed_by FROM user_club"))
    assert got == {"U_HEAD": None, "U_NEW": "U_HEAD", "U_OLD": None, "U_KID": None}
    command.downgrade(cfg, "core@core_0013")
    with sqlite3.connect(path) as c:
        assert "appointed_by" not in {r[1] for r in c.execute('PRAGMA table_info("user_club")')}


def _try_accept(app: FastAPI, url: str, username: str) -> int:
    with TestClient(app) as guest:
        body = {
            "token": url.rsplit("/", 1)[1],
            "username": username,
            "display_name": username.title(),
            "password": PASSWORD,
        }
        return guest.post("/api/v1/invitations/accept", json=body).status_code


def test_acceptance_rechecks_the_coach(
    app: FastAPI, admin_client: TestClient, db: Session, seed: Seed
) -> None:
    head_id, head = _staff(app, admin_client, db, "head", "head_coach")
    lost = _invite(head, "coach")
    kept = _invite(head, "assistant")
    # The right is taken away before the link is used: it no longer works.
    _set(admin_client, head_id, "staff.appoint", "read")
    assert _try_accept(app, lost["url"], "late") == 410
    assert _try_accept(app, kept["url"], "late") == 410
    _set(admin_client, head_id, "staff.appoint", "write")
    # Demoted to a plain coach: the coach link no longer works, the assistant one does.
    row = admin_client.get("/api/v1/admin/users").json()
    me = next(u for u in row if u["id"] == head_id)
    r = admin_client.patch(
        f"/api/v1/admin/users/{head_id}",
        json={"display_name": me["display_name"], "club_role": "coach", "is_active": True},
    )
    assert r.status_code == 200, r.text
    assert _try_accept(app, lost["url"], "late") == 410
    # The levels are the coach's at the time of acceptance.
    _set(admin_client, head_id, "athlete.core", "none")
    helper_id, _h = _accept(app, kept["url"], "kept")
    db.expire_all()
    assert db.get(UserClub, (helper_id, seed.club.id)).appointed_by == head_id  # type: ignore[union-attr]
    assert _levels(head, helper_id)["athlete.core"]["level"] == "none"
    # Switched off: none of his links work.
    pending = _invite(head, "assistant")
    r = admin_client.patch(
        f"/api/v1/admin/users/{head_id}",
        json={"display_name": me["display_name"], "is_active": False},
    )
    assert r.status_code == 200, r.text
    assert _try_accept(app, pending["url"], "later") == 410
    db.expire_all()
    assert db.scalar(select(User).where(User.username.in_(("late", "later")))) is None


def test_revoked_and_expired_links(app: FastAPI, admin_client: TestClient, db: Session) -> None:
    _hid, head = _staff(app, admin_client, db, "head", "head_coach")
    revoked = _invite(head, "assistant")
    assert head.delete(f"{TEAM}/invitations/{revoked['id']}").status_code == 204
    assert _try_accept(app, revoked["url"], "nope") == 410
    assert head.get(TEAM).json()["invitations"] == []
    expired = _invite(head, "assistant")
    inv = db.get(Invitation, expired["id"])
    assert inv is not None
    inv.expires_at = datetime(2020, 1, 1)
    db.commit()
    assert _try_accept(app, expired["url"], "nope") == 410
    assert [i["state"] for i in head.get(TEAM).json()["invitations"]] == ["expired"]
    assert 'data-invitation="expired"' in head.get("/my-team").text
    renewed = head.post(f"{TEAM}/invitations/{expired['id']}/renew")
    assert renewed.status_code == 201 and renewed.json()["state"] == "pending"
    assert _try_accept(app, expired["url"], "nope") == 404  # the old link is gone
    _accept(app, renewed.json()["url"], "fresh")


def test_no_preset_and_no_options_from_a_coach(
    app: FastAPI, admin_client: TestClient, db: Session, seed: Seed
) -> None:
    _hid, head = _staff(app, admin_client, db, "head", "head_coach")
    r = head.post(
        f"{TEAM}/invitations", json={"role": "coach", "preset": "head", "club_role": "head_coach"}
    )
    assert r.status_code == 201, r.text
    inv = db.get(Invitation, r.json()["id"])
    assert inv is not None and inv.club_role == "coach" and not inv.preset and not inv.options
    r = head.post(
        "/my-team/invite",
        data={
            "csrf_token": page_csrf(head, "/my-team"),
            "role": "coach",
            "preset": "head",
            "club_role": "head_coach",
            "admin_rights": "1",
        },
        follow_redirects=False,
    )
    assert r.status_code == 303
    db.expire_all()
    made = db.scalars(select(Invitation).where(Invitation.role == "coach")).all()
    assert {(i.club_role, i.preset or "") for i in made} == {("coach", "")}


def test_a_forged_rights_form_is_all_or_nothing(
    app: FastAPI, admin_client: TestClient, db: Session
) -> None:
    coach_id, coach = _staff(app, admin_client, db, "plain", "coach")
    helper_id, _h = _appoint(app, coach, "assistant", "helper")
    before = _levels(coach, helper_id)
    assert before["attendance"]["level"] != "none"
    r = coach.post(
        f"/my-team/{helper_id}/permissions",
        data={
            "csrf_token": page_csrf(coach, f"/my-team/{helper_id}"),
            "level_attendance": "none",
            "level_staff.appoint": "write",
        },
        follow_redirects=False,
    )
    assert r.status_code == 403
    assert _levels(coach, helper_id) == before
    # A read-only right lets him look, not change.
    _set(admin_client, coach_id, "staff.appoint", "read")
    page = coach.get(f"/my-team/{helper_id}")
    assert page.status_code == 200 and "<select" not in page.text
    r = coach.put(
        f"{TEAM}/{helper_id}/permissions", json={"resource": "attendance", "level": "none"}
    )
    assert r.status_code == 403
    assert coach.delete(f"{TEAM}/{helper_id}").status_code == 403
    assert _levels(coach, helper_id) == before


def test_powers_self_and_other_clubs(
    app: FastAPI, admin_client: TestClient, db: Session, seed: Seed
) -> None:
    head_id, head = _staff(app, admin_client, db, "head", "head_coach")
    coach_id, coach = _appoint(app, head, "coach", "second")
    helper_id, _h = _appoint(app, head, "assistant", "third")
    # Himself: never.
    assert head.delete(f"{TEAM}/{head_id}").status_code == 403
    r = head.put(f"{TEAM}/{head_id}/permissions", json={"resource": "team", "level": "none"})
    assert r.status_code == 403
    # A coach given the administrator's powers is the administrator's.
    membership = db.get(UserClub, (coach_id, seed.club.id))
    assert membership is not None
    membership.admin_rights = True
    db.commit()
    assert head.delete(f"{TEAM}/{coach_id}").status_code == 403
    assert coach.get(TEAM).status_code == 403  # nor does he use this page
    people = {p["id"]: p["manageable"] for p in head.get(TEAM).json()["people"]}
    assert people[coach_id] is False
    assert "data-team-person" in head.get("/my-team").text
    # Working in another club too: only the administrator takes him out.
    far = Club(name="Far", slug="far")
    db.add(far)
    db.flush()
    db.add(UserClub(user_id=helper_id, club_id=far.id, role="coach", club_role="assistant"))
    db.commit()
    r = head.delete(f"{TEAM}/{helper_id}")
    assert r.status_code == 403 and r.json()["message"] == "myteam.error.other_clubs"
    db.expire_all()
    assert db.get(User, helper_id).is_active  # type: ignore[union-attr]


def test_the_administrator_restores_a_removed_helper(
    app: FastAPI, admin_client: TestClient, db: Session
) -> None:
    _hid, head = _staff(app, admin_client, db, "head", "head_coach")
    helper_id, _h = _appoint(app, head, "assistant", "helper")
    assert head.delete(f"{TEAM}/{helper_id}").status_code == 200
    assert head.delete(f"{TEAM}/{helper_id}").status_code == 200  # twice: nothing more
    r = admin_client.patch(
        f"/api/v1/admin/users/{helper_id}", json={"display_name": "Helper", "is_active": True}
    )
    assert r.status_code == 200 and r.json()["is_active"] is True, r.text
    back = _signed_in(app, "helper")
    me = back.get("/api/v1/auth/me").json()
    assert me["club_role"] == "assistant"
    assert head.get(TEAM).json()["people"][0]["is_active"] is True


def test_a_super_administrator_is_not_named(
    app: FastAPI, admin_client: TestClient, db: Session, seed: Seed
) -> None:
    r = admin_client.post("/api/v1/admin/invitations", json={"role": "assistant"})
    assert r.status_code == 201, r.text
    helper_id, _h = _accept(app, r.json()["url"], "helper")
    rows = {u["id"]: u for u in admin_client.get("/api/v1/admin/users").json()}
    assert rows[helper_id]["appointed_by"] == seed.admin.id
    add_user(db, seed.club, "plainadmin", PASSWORD, Role.ADMIN)
    plain = _signed_in(app, "plainadmin")
    rows = {u["id"]: u for u in plain.get("/api/v1/admin/users").json()}
    assert "appointed_by" not in rows[helper_id]
    page = plain.get("/admin/users")
    assert page.status_code == 200 and "data-appointed-by" not in page.text
    # Nor does a coach learn that the super-administrator is in the club.
    _hid, head = _staff(app, admin_client, db, "head", "head_coach")
    assert head.get(f"{TEAM}/{seed.admin.id}/permissions").status_code == 404
    assert head.delete(f"{TEAM}/{seed.admin.id}").status_code == 404
    assert head.get(f"/my-team/{seed.admin.id}").status_code == 404


def test_the_pages_render_for_every_role(
    app: FastAPI, admin_client: TestClient, db: Session
) -> None:
    _hid, head = _staff(app, admin_client, db, "head", "head_coach")
    coach_id, coach = _appoint(app, head, "coach", "second")
    helper_id, helper = _appoint(app, coach, "assistant", "third")
    _invite(head, "assistant")
    for c, own in ((head, coach_id), (coach, helper_id)):
        for path in ("/", "/my-team", f"/my-team/{own}"):
            r = c.get(path)
            assert r.status_code == 200, (path, r.status_code)
        assert "Моя команда" in c.get("/my-team").text
        assert "????" not in c.get("/my-team").text
    assert helper.get("/").status_code == 200
    assert helper.get("/my-team").status_code == 403
    for path in ("/admin/users", "/admin/permissions"):
        assert admin_client.get(path).status_code == 200, path
    assert admin_client.get("/my-team").status_code == 403
    assert head.get("/my-team/nope").status_code == 404


def test_the_role_column_switches_it_off_for_the_whole_role(
    app: FastAPI, admin_client: TestClient, db: Session
) -> None:
    _cid, coach = _staff(app, admin_client, db, "plain", "coach")
    pending = _invite(coach, "assistant")
    r = admin_client.put(
        "/api/v1/admin/roles/coach/permissions",
        json={"resource": "staff.appoint", "level": "none"},
    )
    assert r.status_code == 200, r.text
    assert coach.get(TEAM).status_code == 403
    assert 'href="/my-team"' not in coach.get("/").text
    assert _try_accept(app, pending["url"], "late") == 410
    # The head coach's own column is untouched.
    _hid, head = _staff(app, admin_client, db, "head", "head_coach")
    assert head.get(TEAM).json()["can_manage"] is True
    assert admin_client.delete(
        "/api/v1/admin/roles/coach/permissions/staff.appoint"
    ).status_code in (
        200,
        204,
    )
    _accept(app, pending["url"], "late")


def _grant(db: Session, user_id: str, resource: str) -> PermissionGrant | None:
    db.expire_all()
    return db.scalar(
        select(PermissionGrant).where(
            PermissionGrant.user_id == user_id, PermissionGrant.resource == resource
        )
    )


def test_the_coach_never_undoes_the_administrators_levels(
    app: FastAPI, admin_client: TestClient, db: Session, seed: Seed
) -> None:
    head_id, head = _staff(app, admin_client, db, "head", "head_coach")
    coach_id, _coach = _appoint(app, head, "coach", "second")
    assert _levels(head, coach_id)["staff.appoint"]["level"] == "write"
    _set(admin_client, coach_id, "staff.appoint", "none")
    _set(admin_client, coach_id, "athlete.core", "read")
    levels = _levels(head, coach_id)
    assert levels["staff.appoint"]["cap"] == "none" and levels["athlete.core"]["cap"] == "read"
    for resource, level in (("staff.appoint", "write"), ("athlete.core", "write")):
        r = head.put(f"{TEAM}/{coach_id}/permissions", json={"resource": resource, "level": level})
        assert r.status_code == 403, r.text
    # A forged form gets the same answer.
    r = head.post(
        f"/my-team/{coach_id}/permissions",
        data={"csrf_token": page_csrf(head, f"/my-team/{coach_id}"), "level_athlete.core": "write"},
        follow_redirects=False,
    )
    assert r.status_code == 403
    grant = _grant(db, coach_id, "athlete.core")
    assert grant is not None and grant.level == "read" and grant.updated_by == seed.admin.id

    # Lowering is fine and the row stays the administrator's: no way back up.
    r = head.put(
        f"{TEAM}/{coach_id}/permissions", json={"resource": "athlete.core", "level": "none"}
    )
    assert r.status_code == 200, r.text
    grant = _grant(db, coach_id, "athlete.core")
    assert grant is not None and grant.level == "none" and grant.updated_by == seed.admin.id
    assert db.scalars(
        select(AuditLog).where(
            AuditLog.entity_type == "permission_grant", AuditLog.actor_id == head_id
        )
    ).all()
    r = head.put(
        f"{TEAM}/{coach_id}/permissions", json={"resource": "athlete.core", "level": "read"}
    )
    assert r.status_code == 403

    # The defaults switched off for the person (a preset): every level is a ceiling.
    membership = db.get(UserClub, (coach_id, seed.club.id))
    assert membership is not None
    membership.inherit_defaults = False
    db.commit()
    levels = _levels(head, coach_id)
    assert all(RANK[row["cap"]] <= RANK[row["level"]] for row in levels.values())
    assert levels["attendance"]["level"] == "none"
    r = head.put(f"{TEAM}/{coach_id}/permissions", json={"resource": "attendance", "level": "read"})
    assert r.status_code == 403


def test_a_helper_never_keeps_more_than_his_coach(
    app: FastAPI, admin_client: TestClient, db: Session, seed: Seed
) -> None:
    head_id, head = _staff(app, admin_client, db, "head", "head_coach")
    coach_id, coach = _appoint(app, head, "coach", "second")
    helper_id, _helper = _appoint(app, coach, "assistant", "third")
    assert RANK[_levels(coach, helper_id)["athlete.core"]["level"]] >= 1
    # The administrator lowers the head coach: down the whole line, in his name.
    _set(admin_client, head_id, "athlete.core", "none")
    for user_id in (coach_id, helper_id):
        grant = _grant(db, user_id, "athlete.core")
        assert grant is not None and grant.level == "none"
        assert grant.updated_by == seed.admin.id
        assert db.scalars(
            select(AuditLog).where(
                AuditLog.entity_type == "permission_grant",
                AuditLog.entity_id == grant.id,
                AuditLog.actor_id == seed.admin.id,
            )
        ).all()
    # A role's default lowered: the appointees of that role's people come down too.
    before = _levels(coach, helper_id)["attendance"]["level"]
    assert RANK[before] >= 1
    r = admin_client.put(
        "/api/v1/admin/roles/coach/permissions", json={"resource": "attendance", "level": "none"}
    )
    assert r.status_code == 200, r.text
    grant = _grant(db, helper_id, "attendance")
    assert grant is not None and grant.level == "none" and grant.updated_by == seed.admin.id
    # Raising the coach again does not raise the helper: that is the administrator's.
    _set(admin_client, head_id, "athlete.core", "write")
    grant = _grant(db, helper_id, "athlete.core")
    assert grant is not None and grant.level == "none"


def test_invitations_the_coach_no_longer_handles(
    app: FastAPI, admin_client: TestClient, db: Session, seed: Seed
) -> None:
    head_id, head = _staff(app, admin_client, db, "head", "head_coach")
    coach_inv = _invite(head, "coach")
    helper_inv = _invite(head, "assistant")
    membership = db.get(UserClub, (head_id, seed.club.id))
    assert membership is not None
    membership.set_club_role("coach")
    db.commit()
    flags = {i["id"]: i["can_manage"] for i in head.get(TEAM).json()["invitations"]}
    assert flags == {coach_inv["id"]: False, helper_inv["id"]: True}
    page = head.get("/my-team").text
    assert f"/my-team/invitations/{coach_inv['id']}/renew" not in page
    assert f"/my-team/invitations/{coach_inv['id']}/revoke" not in page
    assert f"/my-team/invitations/{helper_inv['id']}/revoke" in page
