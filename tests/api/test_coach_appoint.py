"""A coach appoints his own helpers (owner's decision Q2-6): a head coach invites coaches
and assistants, a coach assistants; their rights are never wider than the appointer's own
and the role's default; he manages only the people he appointed; removal is soft."""

from __future__ import annotations

import sqlite3
from pathlib import Path
from typing import Any

from alembic import command
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core import migrate
from app.core.models import AuditLog, Club, PermissionGrant, User, UserClub
from tests.conftest import Seed, make_settings, page_csrf, web_login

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
