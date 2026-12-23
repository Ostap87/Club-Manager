"""Separate roles (owner's decision Q2): head coach, coach, assistant, parent and athlete,
each with default rights the administrator can change, and people's own levels on top."""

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
from app.core.models import AuditLog, PermissionGrant, User, UserClub
from tests.api.conftest_b import athlete, club
from tests.api.test_portal import _athlete, _born, _invite, _join, _link
from tests.conftest import Seed, make_settings, web_login

PASSWORD = "Long-Enough-Pass-2026"


def _user(admin: TestClient, username: str, role: str) -> dict[str, Any]:
    body = {"username": username, "display_name": username.title(), "role": role}
    r = admin.post("/api/v1/admin/users", json={**body, "password": PASSWORD})
    assert r.status_code == 201, r.text
    return dict(r.json())


def _signed_in(app: FastAPI, username: str) -> TestClient:
    c = TestClient(app)
    web_login(c, username, PASSWORD)
    return c


def _me(c: TestClient) -> dict[str, Any]:
    return dict(c.get("/api/v1/auth/me").json())


def test_each_staff_role_gets_its_defaults(app: FastAPI, admin_client: TestClient) -> None:
    roles = {r["role"]: r for r in admin_client.get("/api/v1/admin/roles").json()}
    assert list(roles) == ["head_coach", "coach", "assistant", "reception"]
    assert all(r["changed"] == [] for r in roles.values())
    for role in roles:
        made = _user(admin_client, f"u_{role}", role)
        assert (made["role"], made["tier"]) == (role, "coach")
        me = _me(_signed_in(app, f"u_{role}"))
        assert (me["role"], me["club_role"]) == ("coach", role)
        # The role's defaults are the person's rights (admin-only resources stay closed).
        for key, level in roles[role]["levels"].items():
            assert me["permissions"][key] == level, (role, key)
    assert roles["head_coach"]["levels"]["athlete.identity"] == "write"
    assert roles["assistant"]["levels"]["membership.payment"] == "none"
    given = {k: v for k, v in roles["reception"]["levels"].items() if v != "none"}
    assert given == {"attendance.scan": "write", "training.group": "read"}
    admin = _me(admin_client)
    assert (admin["role"], admin["club_role"]) == ("admin", "admin")
    users = {u["username"]: u for u in admin_client.get("/api/v1/admin/users").json()}
    assert (users["admin"]["role"], users["coach"]["role"]) == ("admin", "coach")


def test_role_defaults_and_own_levels_are_audited(
    app: FastAPI, admin_client: TestClient, db: Session, seed: Seed
) -> None:
    helper = _user(admin_client, "helper", "assistant")
    c = _signed_in(app, "helper")
    assert _me(c)["permissions"]["attendance"] == "write"

    url = "/api/v1/admin/roles/assistant/permissions"
    r = admin_client.put(url, json={"resource": "attendance", "level": "read"})
    assert r.status_code == 200 and r.json() == {"level": "read"}
    assert _me(c)["permissions"]["attendance"] == "read"
    roles = {x["role"]: x for x in admin_client.get("/api/v1/admin/roles").json()}
    assert roles["assistant"]["changed"] == ["attendance"]
    assert roles["coach"]["changed"] == []  # other roles keep theirs
    bad = admin_client.put(url, json={"resource": "sport.reference", "level": "read"})
    assert bad.status_code == 422  # admin-only resources are not in any role
    assert (
        admin_client.put(
            "/api/v1/admin/roles/admin/permissions",
            json={"resource": "attendance", "level": "read"},
        ).status_code
        == 404
    )

    # The person's own level wins over the role's default; clearing it brings the role back.
    body = {"user_id": helper["id"], "resource": "attendance", "level": "write"}
    assert admin_client.put("/api/v1/admin/permissions", json=body).status_code == 204
    assert _me(c)["permissions"]["attendance"] == "write"
    matrix = admin_client.get("/api/v1/admin/permissions").json()
    row = next(x for x in matrix["coaches"] if x["id"] == helper["id"])
    assert (row["role"], row["inherit"], row["own"]) == ("assistant", True, ["attendance"])
    cleared = admin_client.delete(f"/api/v1/admin/permissions/{helper['id']}/attendance")
    assert cleared.status_code == 200 and cleared.json() == {"level": "read"}
    assert _me(c)["permissions"]["attendance"] == "read"

    # Back to the built-in default: the club's row goes.
    r = admin_client.delete(f"{url}/attendance")
    assert r.status_code == 200 and r.json() == {"level": "write"}
    assert _me(c)["permissions"]["attendance"] == "write"

    assert admin_client.put("/api/v1/admin/permissions", json=body | {"level": "none"})
    assert admin_client.post(f"/api/v1/admin/permissions/{helper['id']}/reset").status_code == 204
    assert _me(c)["permissions"]["attendance"] == "write"

    entries = db.scalars(select(AuditLog).order_by(AuditLog.created_at, AuditLog.id)).all()
    role_changes = [(a.action, a.entity_type) for a in entries if a.entity_type == "role_grant"]
    assert role_changes == [("create", "role_grant"), ("purge", "role_grant")]
    own = [a.action for a in entries if a.entity_type == "permission_grant"]
    assert own.count("purge") == 2 and own.count("create") == 2
    reset = [a for a in entries if a.action == "permission_reset"]
    assert [(a.entity_id, a.actor_id, a.summary) for a in reset] == [
        (helper["id"], seed.admin.id, "assistant")
    ]


def test_only_the_administrator_edits_the_rights(coach_client: TestClient, seed: Seed) -> None:
    assert coach_client.get("/api/v1/admin/roles").status_code == 403
    url = "/api/v1/admin/roles/coach/permissions"
    assert (
        coach_client.put(url, json={"resource": "attendance", "level": "write"}).status_code == 403
    )
    assert coach_client.post(f"/api/v1/admin/permissions/{seed.coach.id}/reset").status_code == 403


def test_no_staff_role_ever_deletes(app: FastAPI, admin_client: TestClient) -> None:
    aid = athlete(admin_client, "Видалений", club(admin_client, "Клуб"))
    for role in ("head_coach", "coach", "assistant"):
        r = admin_client.put(
            f"/api/v1/admin/roles/{role}/permissions",
            json={"resource": "athlete.core", "level": "write"},
        )
        assert r.status_code == 200
        _user(admin_client, f"del_{role}", role)
        c = _signed_in(app, f"del_{role}")
        assert _me(c)["permissions"]["athlete.core"] == "write"
        assert c.delete(f"/api/v1/athletes/{aid}").status_code == 403, role
    assert admin_client.get(f"/api/v1/athletes/{aid}").status_code == 200


def test_changing_the_role_drops_own_levels(
    admin_client: TestClient, db: Session, seed: Seed
) -> None:
    made = _user(admin_client, "lead", "head_coach")
    body = {"user_id": made["id"], "resource": "mail", "level": "read"}
    assert admin_client.put("/api/v1/admin/permissions", json=body).status_code == 204
    r = admin_client.patch(
        f"/api/v1/admin/users/{made['id']}",
        json={"display_name": "Lead", "role": "assistant", "is_active": True},
    )
    assert r.status_code == 200 and (r.json()["role"], r.json()["tier"]) == ("assistant", "coach")
    db.expire_all()
    assert (
        db.scalars(select(PermissionGrant).where(PermissionGrant.user_id == made["id"])).all() == []
    )
    membership = db.get(UserClub, (made["id"], seed.club.id))
    assert membership is not None and membership.club_role == "assistant"
    # A cabinet role is not a staff role to pick.
    r = admin_client.patch(
        f"/api/v1/admin/users/{made['id']}",
        json={"display_name": "Lead", "role": "parent", "is_active": True},
    )
    assert r.status_code == 422


def test_an_old_client_sending_the_tier_keeps_the_role(
    admin_client: TestClient, db: Session, seed: Seed
) -> None:
    made = _user(admin_client, "lead", "head_coach")
    url = f"/api/v1/admin/users/{made['id']}"
    body = {"user_id": made["id"], "resource": "mail", "level": "read"}
    assert admin_client.put("/api/v1/admin/permissions", json=body).status_code == 204

    def own() -> list[PermissionGrant]:
        db.expire_all()
        return list(
            db.scalars(select(PermissionGrant).where(PermissionGrant.user_id == made["id"]))
        )

    # `role` as the tier (what clients sent before the roles): nothing changes.
    for sent in ({"role": "coach"}, {}):
        r = admin_client.patch(url, json={"display_name": "Lead", "is_active": True} | sent)
        assert r.status_code == 200 and r.json()["role"] == "head_coach", r.text
        assert len(own()) == 1
    # The exact role changes it, and wins over `role`.
    r = admin_client.patch(
        url,
        json={"display_name": "Lead", "role": "coach", "club_role": "coach", "is_active": True},
    )
    assert r.status_code == 200 and r.json()["role"] == "coach"
    assert own() == []
    membership = db.get(UserClub, (made["id"], seed.club.id))
    assert membership is not None and membership.club_role == "coach"
    # A role that is not the tier still works as before.
    r = admin_client.patch(
        url, json={"display_name": "Lead", "role": "assistant", "is_active": True}
    )
    assert r.status_code == 200 and r.json()["role"] == "assistant"


def test_the_superadministrator_is_hidden_from_the_api_and_the_audit(
    app: FastAPI, admin_client: TestClient, db: Session, seed: Seed
) -> None:
    root = db.scalar(select(User).where(User.is_superadmin.is_(True)))
    assert root is not None
    deputy = _admin(app, admin_client, db, "deputy")
    # The super-administrator's place in the club changes: an audited entry about them.
    r = admin_client.patch(
        f"/api/v1/admin/users/{root.id}",
        json={"display_name": "Root", "role": "admin", "is_active": True},
    )
    assert r.status_code == 200
    assert r.json()["is_superadmin"] is True
    db.add(
        AuditLog(
            club_id=seed.club.id,
            actor_id=root.id,
            action="update",
            entity_type="user_club",
            entity_id=f"{root.id}:{seed.club.id}",
        )
    )
    db.commit()

    users = deputy.get("/api/v1/admin/users").json()
    assert root.id not in {u["id"] for u in users} and users
    assert all("is_superadmin" not in u for u in users)
    seen = {u["id"]: u for u in admin_client.get("/api/v1/admin/users").json()}
    assert seen[root.id]["is_superadmin"] is True

    # The change log is the super-administrator's alone; another administrator is
    # refused with the neutral text.
    rows = admin_client.get("/api/v1/admin/audit", params={"entity_type": "user_club"}).json()
    assert any((e["entity_id"] or "").startswith(f"{root.id}:") for e in rows)
    refused = deputy.get("/api/v1/admin/audit", params={"entity_type": "user_club"})
    assert refused.status_code == 403 and root.id not in refused.text
    page = deputy.get("/admin/audit", params={"entity_type": "user_club"})
    assert page.status_code == 403 and root.id not in page.text


def test_invitation_carries_the_role(admin_client: TestClient) -> None:
    inv = admin_client.post(
        "/api/v1/admin/invitations", json={"role": "head_coach", "display_name": "Іван"}
    ).json()
    assert (inv["role"], inv["tier"]) == ("head_coach", "coach")
    # The deprecated preset of a coach invitation names the role it stands for.
    old = admin_client.post(
        "/api/v1/admin/invitations", json={"role": "coach", "preset": "assistant"}
    ).json()
    assert (old["role"], old["tier"]) == ("assistant", "coach")
    listed = {i["id"]: i["role"] for i in admin_client.get("/api/v1/admin/invitations").json()}
    assert listed == {inv["id"]: "head_coach", old["id"]: "assistant"}
    bad = admin_client.post("/api/v1/admin/invitations", json={"role": "parent"})
    assert bad.status_code == 422
    # A preset belongs to the plain coach role only (the old way to name the others).
    for role in ("head_coach", "assistant", "admin"):
        body = {"role": role, "preset": "viewer"}
        r = admin_client.post("/api/v1/admin/invitations", json=body)
        assert r.status_code == 422 and r.json()["detail"]["errors"] == {
            "preset": "validation.invalid_choice"
        }


def test_parent_role_follows_the_links_and_sees_only_linked_children(
    app: FastAPI, admin_client: TestClient, db: Session, seed: Seed
) -> None:
    child = _athlete(admin_client, "Дитина", _born(9))
    stranger = _athlete(admin_client, "Чужий", _born(10))
    parent = _join(app, _invite(admin_client, child, "parent")["url"], "tato", "Тато")
    me = _me(parent)
    assert (me["role"], me["club_role"]) == ("athlete", "parent")
    assert [a["id"] for a in parent.get("/api/v1/my/athletes").json()] == [child]
    assert "Чужий" not in parent.get(f"/my?a={stranger}").text
    assert parent.get(f"/my/photo/{stranger}").status_code == 404
    assert parent.get("/api/v1/athletes").status_code == 403

    user = db.scalar(select(User).where(User.username == "tato"))
    assert user is not None
    page = admin_client.get(f"/admin/users/{user.id}").text
    assert "data-fixed-role>Батьки або представник<" in page
    # The parent is also an athlete of the club: the cabinet role is "athlete".
    own = _athlete(admin_client, "Тато", _born(30))
    link = _link(admin_client, own, user_id=user.id, relation="self")
    assert _me(parent)["club_role"] == "athlete"
    users = {u["username"]: u for u in admin_client.get("/api/v1/admin/users").json()}
    assert (users["tato"]["role"], users["tato"]["tier"]) == ("athlete", "athlete")
    # The own link ended: a parent again.
    r = admin_client.delete(f"/api/v1/athletes/{own}/account/links/{link['id']}")
    assert r.status_code == 204
    assert _me(parent)["club_role"] == "parent"


def test_the_superadministrators_role_is_never_shown(
    app: FastAPI, admin_client: TestClient, db: Session, seed: Seed
) -> None:
    body = {"username": "deputy", "display_name": "Deputy", "role": "admin"}
    r = admin_client.post(
        "/api/v1/admin/users", json={**body, "email": "deputy@example.com", "password": PASSWORD}
    )
    assert r.status_code == 201, r.text
    other = r.json()
    root = db.scalar(select(User).where(User.is_superadmin.is_(True)))
    assert root is not None and root.username == seed.admin.username
    label = "Адміністратор"
    made = db.get(User, other["id"])
    assert made is not None
    made.must_change_password = False
    db.commit()
    deputy = _signed_in(app, "deputy")
    users = deputy.get("/admin/users").text
    # Other administrators do not see the super-administrator at all (roles.md §10.7).
    assert f'data-user-card="{root.username}"' not in users
    deputy_card = users.split('data-user-card="deputy"')[1].split("</details>")[0]
    assert label in deputy_card
    assert deputy.get(f"/admin/users/{root.id}").status_code == 404
    assert 'id="f-role"' in deputy.get(f"/admin/users/{other['id']}").text
    found = deputy.get("/search", params={"scope": "users", "q": root.username}).text
    assert f"/admin/users/{root.id}" not in found
    # He still sees himself, without the role's name.
    own = admin_client.get("/admin/users").text
    root_card = own.split(f'data-user-card="{root.username}"')[1].split("</details>")[0]
    assert label not in root_card


def _admin(app: FastAPI, admin_client: TestClient, db: Session, username: str) -> TestClient:
    """An administrator who is not the super-administrator, signed in."""
    body = {"username": username, "display_name": username.title(), "role": "admin"}
    r = admin_client.post(
        "/api/v1/admin/users",
        json={**body, "email": f"{username}@example.com", "password": PASSWORD},
    )
    assert r.status_code == 201, r.text
    made = db.get(User, r.json()["id"])
    assert made is not None and not made.is_superadmin
    made.must_change_password = False
    db.commit()
    return _signed_in(app, username)


SUPERADMIN_ONLY = "admin.users.error.superadmin_only"


def _refused(r: Any) -> None:
    assert r.status_code == 403, r.text
    if r.headers["content-type"].startswith("application/json"):
        assert r.json()["message"] == SUPERADMIN_ONLY
    else:
        assert "адміністраторів ви не можете" in r.text


def test_only_the_superadministrator_makes_and_unmakes_administrators(
    app: FastAPI, admin_client: TestClient, db: Session, seed: Seed
) -> None:
    deputy = _admin(app, admin_client, db, "deputy")
    other = _admin(app, admin_client, db, "other")
    other_id = _me(other)["id"]
    coach = _user(admin_client, "plain", "coach")
    new_admin = {
        "username": "boss",
        "display_name": "Boss",
        "role": "admin",
        "email": "boss@example.com",
        "password": PASSWORD,
    }

    # Creating, inviting or promoting an administrator.
    _refused(deputy.post("/api/v1/admin/users", json=new_admin))
    _refused(deputy.post("/admin/users", data=new_admin))
    _refused(deputy.post("/api/v1/admin/invitations", json={"role": "admin"}))
    _refused(deputy.post("/admin/invitations", data={"role": "admin"}))
    promote = {"display_name": "Plain", "role": "admin", "is_active": True}
    _refused(deputy.patch(f"/api/v1/admin/users/{coach['id']}", json=promote))
    _refused(
        deputy.patch(
            f"/api/v1/admin/users/{coach['id']}",
            json=promote | {"role": None, "club_role": "admin"},
        )
    )
    _refused(deputy.post(f"/admin/users/{coach['id']}", data=promote | {"is_active": "true"}))
    # Demoting, deactivating, deleting or restoring one.
    demote = {"display_name": "Other", "role": "coach", "is_active": True}
    _refused(deputy.patch(f"/api/v1/admin/users/{other_id}", json=demote))
    _refused(
        deputy.patch(
            f"/api/v1/admin/users/{other_id}", json=demote | {"role": "admin", "is_active": False}
        )
    )
    _refused(
        deputy.post(
            f"/admin/users/{other_id}",
            data={"display_name": "Other", "role": "coach", "is_active": "true"},
        )
    )
    _refused(deputy.delete(f"/api/v1/admin/users/{other_id}"))
    _refused(deputy.post(f"/admin/users/{other_id}/delete"))
    # A link to an administrator's invitation is the super-administrator's too.
    invited = admin_client.post("/api/v1/admin/invitations", json={"role": "admin"})
    assert invited.status_code == 201
    _refused(deputy.post(f"/api/v1/admin/invitations/{invited.json()['id']}/renew"))
    _refused(deputy.post(f"/admin/invitations/{invited.json()['id']}/renew"))
    db.expire_all()
    for uid, role in ((coach["id"], "coach"), (other_id, "admin")):
        user = db.get(User, uid)
        assert user is not None and user.is_active and user.deleted_at is None
        membership = db.get(UserClub, (uid, seed.club.id))
        assert membership is not None and membership.club_role == role
    assert db.scalar(select(User).where(User.username == "boss")) is None

    # What stays the administrator's: other people, and an administrator's name.
    assert deputy.post("/api/v1/admin/users", json=new_admin | {"role": "coach"}).status_code == 201
    renamed = {"display_name": "Other Two", "role": "admin", "is_active": True}
    assert deputy.patch(f"/api/v1/admin/users/{other_id}", json=renamed).status_code == 200

    # The forms offer none of it.
    page = deputy.get("/admin/users").text
    assert '<option value="admin"' not in page
    assert '<option value="admin"' in admin_client.get("/admin/users").text
    assert f"/admin/invitations/{invited.json()['id']}/renew" not in page
    edit = deputy.get(f"/admin/users/{other_id}").text
    assert f"/admin/users/{other_id}/delete" not in edit
    assert 'name="is_active" value="true" checked disabled' in edit

    # The super-administrator does all of it.
    address = "plain@example.com"
    with_email = promote | {"email": address, "confirmed_email": address}
    r = admin_client.patch(f"/api/v1/admin/users/{coach['id']}", json=with_email)
    assert r.status_code == 200 and r.json()["role"] == "admin"
    assert admin_client.delete(f"/api/v1/admin/users/{other_id}").status_code == 204
    _refused(deputy.post(f"/api/v1/admin/users/{other_id}/restore"))
    _refused(deputy.post(f"/admin/users/{other_id}/restore"))
    assert f"/admin/users/{other_id}/restore" not in deputy.get("/admin/users?deleted=true").text
    assert admin_client.post(f"/api/v1/admin/users/{other_id}/restore").status_code == 204


# ---- the migration -----------------------------------------------------------------------


def _insert(c: sqlite3.Connection, table: str, **values: Any) -> None:
    """A row with ``values``; other required columns get a filler of their type."""
    for _cid, name, kind, notnull, default, _pk in c.execute(f'PRAGMA table_info("{table}")'):
        if name in values or not notnull or default is not None:
            continue
        kind = kind.upper()
        if "INT" in kind or "BOOL" in kind or "NUMERIC" in kind:
            values[name] = 0
        elif "DATE" in kind:
            values[name] = "2026-01-01 00:00:00"
        else:
            values[name] = f"{table}-{name}-{len(values)}"
    cols = ", ".join(f'"{k}"' for k in values)
    marks = ", ".join("?" for _ in values)
    sql = f'INSERT INTO "{table}" ({cols}) VALUES ({marks})'  # noqa: S608 - test-only, fixed names
    c.execute(sql, list(values.values()))


def test_migration_turns_presets_and_links_into_roles(tmp_path: Path) -> None:
    settings = make_settings(tmp_path)
    settings.ensure_dirs()
    cfg = migrate.alembic_config(settings)
    cfg.attributes["no_logging"] = True
    path = Path(str(cfg.get_main_option("sqlalchemy.url")).removeprefix("sqlite:///"))
    command.upgrade(cfg, "heads")
    command.downgrade(cfg, "core@core_0011")
    with sqlite3.connect(path) as c:
        assert "club_role" not in {r[1] for r in c.execute('PRAGMA table_info("user_club")')}
        _insert(c, "club", id="C1", name="Club", slug="club")
        for n in range(5):
            _insert(c, "athlete", id=f"A{n}", club_id="C1", deleted_at=None)
        people = {
            "U_ADMIN": "admin",
            "U_HEAD": "coach",  # preset "head", then one own change
            "U_ASSIST": "coach",  # preset "coach", later "assistant"
            "U_PLAIN": "coach",  # levels set one by one, no preset
            "U_PARENT": "athlete",
            "U_SELF": "athlete",
            "U_BOTH": "athlete",
        }
        for uid, role in people.items():
            _insert(c, "user", id=uid, username=uid.lower(), display_name=uid)
            _insert(c, "user_club", user_id=uid, club_id="C1", role=role)
        for n, (uid, preset) in enumerate(
            [("U_HEAD", "head"), ("U_ASSIST", "coach"), ("U_ASSIST", "assistant")]
        ):
            _insert(
                c,
                "audit_log",
                id=f"AUD{n}",
                club_id="C1",
                action="permission_preset",
                entity_type="user",
                entity_id=uid,
                summary=preset,
                created_at=f"2026-01-0{n + 1} 00:00:00",
            )

        def grant(uid: str, resource: str, level: str) -> None:
            _insert(
                c,
                "permission_grant",
                id=f"G-{uid}-{resource}",
                club_id="C1",
                user_id=uid,
                resource=resource,
                level=level,
            )

        grant("U_HEAD", "athlete.core", "write")  # = the head coach's default
        grant("U_HEAD", "mail", "read")  # changed by hand (default: write)
        # "athlete.identity" has no row: the head coach had none, the default is write.
        grant("U_ASSIST", "attendance", "write")  # = default
        grant("U_PLAIN", "attendance", "read")
        for n, (uid, relation, ended) in enumerate(
            [
                ("U_PARENT", "parent", None),
                ("U_SELF", "self", None),
                ("U_BOTH", "parent", None),
                ("U_BOTH", "self", None),
                ("U_SELF", "parent", "2026-01-01 00:00:00"),
            ]
        ):
            _insert(
                c,
                "portal_link",
                id=f"L{n}",
                club_id="C1",
                user_id=uid,
                athlete_id=f"A{n}",
                relation=relation,
                ended_at=ended,
                deleted_at=None,
            )
        # Waiting coach invitations: without a preset (no levels), one already used, and
        # one with a preset of its own.
        for inv_id, preset, accepted in [
            ("I_BARE", None, None),
            ("I_USED", None, "2026-01-01 00:00:00"),
            ("I_VIEW", "viewer", None),
        ]:
            _insert(
                c,
                "invitation",
                id=inv_id,
                token_hash=inv_id,
                club_id="C1",
                role="coach",
                preset=preset,
                options="{}",
                created_by="U_ADMIN",
                accepted_at=accepted,
                revoked_at=None,
            )

    command.upgrade(cfg, "heads")
    with sqlite3.connect(path) as c:
        roles = {
            uid: (role, inherit)
            for uid, role, inherit in c.execute(
                "SELECT user_id, club_role, inherit_defaults FROM user_club"
            )
        }
        assert roles == {
            "U_ADMIN": ("admin", 0),
            "U_HEAD": ("head_coach", 1),
            "U_ASSIST": ("assistant", 1),
            "U_PLAIN": ("coach", 0),
            "U_PARENT": ("parent", 0),
            "U_SELF": ("athlete", 0),
            "U_BOTH": ("athlete", 0),
        }
        grants = {
            (u, r): lvl
            for u, r, lvl in c.execute("SELECT user_id, resource, level FROM permission_grant")
        }
        # Only what differs from the role's default stays the person's own level; a missing
        # one that the role would open is written down as "none".
        head = {r: lvl for (u, r), lvl in grants.items() if u == "U_HEAD"}
        assert head["mail"] == "read" and "athlete.core" not in head
        assert all(lvl in ("none", "read") for lvl in head.values())
        assert head["athlete.identity"] == "none"
        # Every resource of the time is covered, the club summary and trials included.
        assert head["summary"] == head["trial"] == "none"
        assert ("U_ASSIST", "attendance") not in grants
        assert grants[("U_PLAIN", "attendance")] == "read"
        invitations = dict(c.execute("SELECT id, preset FROM invitation"))
        # The bare invitation still gives no levels, rather than the coach role's defaults.
        assert invitations == {"I_BARE": "none", "I_USED": None, "I_VIEW": "viewer"}
        c.execute("UPDATE invitation SET club_role = 'coach'")
        # The tier check holds.
        try:
            c.execute("UPDATE user_club SET club_role = 'parent' WHERE user_id = 'U_HEAD'")
        except sqlite3.IntegrityError:
            pass
        else:
            raise AssertionError("the tier check is missing")

    # Down again: the inherited levels become own ones, so nobody gains or loses access.
    command.downgrade(cfg, "core@core_0011")
    with sqlite3.connect(path) as c:
        after = {
            (u, r): lvl
            for u, r, lvl in c.execute("SELECT user_id, resource, level FROM permission_grant")
        }
        assert after[("U_HEAD", "athlete.core")] == "write"
        assert after[("U_HEAD", "mail")] == "read"
        assert after[("U_HEAD", "athlete.identity")] == "none"
        assert after[("U_HEAD", "trial")] == "none"
        assert after[("U_ASSIST", "attendance")] == "write"
        assert ("U_ASSIST", "membership.payment") not in after  # none stays no row
        # A preset of the invitation's own survives; a bare coach invitation gets the
        # preset its role came from.
        invitations = dict(c.execute("SELECT id, preset FROM invitation"))
        assert invitations == {"I_BARE": "none", "I_USED": "coach", "I_VIEW": "viewer"}
        assert "role_grant" not in {
            r[0] for r in c.execute("SELECT name FROM sqlite_master WHERE type = 'table'")
        }
    command.upgrade(cfg, "heads")
