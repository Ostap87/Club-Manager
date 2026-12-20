"""Administrators act only in their clubs and with the rights the super-administrator gave
them; a coach may be given the administrator's powers in one club (owner's decision Q8)."""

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
from app.core.context import Actor
from app.core.models import (
    AuditLog,
    Club,
    Invitation,
    PermissionGrant,
    Role,
    User,
    UserClub,
)
from app.core.rbac.admin_rights import (
    ADMIN_RIGHTS,
    MODULE_AREAS,
    MODULE_SUPERADMIN_AREAS,
    UnknownAdminPath,
    module_area_right,
    module_superadmin_only,
    route_right,
)
from app.core.rbac.permissions import Level, resources
from app.core.settings_nav import build as build_admin_tabs
from app.modules.athletes.models import Athlete
from tests.api.conftest_b import athlete
from tests.api.test_roles import _insert
from tests.conftest import ADMIN_PASSWORD, Seed, add_user, make_settings, page_csrf, web_login

PASSWORD = "Long-Enough-Pass-2026"
RIGHTS = "/api/v1/admin/admin-rights"


def _signed_in(app: FastAPI, username: str, password: str = PASSWORD) -> TestClient:
    c = TestClient(app)
    web_login(c, username, password)
    return c


def _staff(admin: TestClient, db: Session, username: str, role: str) -> str:
    """A staff account made by the super-administrator, ready to sign in."""
    body = {"username": username, "display_name": username.title(), "role": role}
    r = admin.post(
        "/api/v1/admin/users",
        json={**body, "email": f"{username}@example.com", "password": PASSWORD},
    )
    assert r.status_code == 201, r.text
    made = db.get(User, r.json()["id"])
    assert made is not None and not made.is_superadmin
    made.must_change_password = False
    db.commit()
    return made.id


def _club_b(db: Session) -> tuple[Club, User]:
    other = Club(name="Club B", slug="club-b")
    db.add(other)
    db.flush()
    return other, add_user(db, other, "admin_b", ADMIN_PASSWORD, Role.ADMIN)


def _refused(r: Any) -> None:
    assert r.status_code == 403, r.text


# ---- an administrator of club A ----------------------------------------------------------


def test_admin_of_club_a_never_reaches_club_b(
    app: FastAPI, admin_client: TestClient, db: Session, seed: Seed
) -> None:
    _staff(admin_client, db, "deputy", "admin")
    deputy = _signed_in(app, "deputy")
    _, admin_b = _club_b(db)
    b = _signed_in(app, "admin_b", ADMIN_PASSWORD)
    theirs = athlete(b, "Бетта", None)
    coach_b = _staff(b, db, "coach_b", "coach")
    # Club A's business data is open to its administrator; club B's never is.
    ours = athlete(deputy, "Альфа", None)
    listed = {a["id"] for a in deputy.get("/api/v1/athletes").json()["items"]}
    assert ours in listed and theirs not in listed
    assert deputy.get(f"/api/v1/athletes/{theirs}").status_code == 404
    assert deputy.patch(f"/api/v1/athletes/{theirs}", json={"notes": "x"}).status_code == 404
    users = {u["id"] for u in deputy.get("/api/v1/admin/users").json()}
    assert coach_b not in users and admin_b.id not in users
    body = {"display_name": "X", "role": "coach", "is_active": False}
    assert deputy.patch(f"/api/v1/admin/users/{coach_b}", json=body).status_code == 404
    assert deputy.get(f"/admin/users/{coach_b}").status_code == 404
    # And the other way round.
    assert b.get(f"/api/v1/athletes/{ours}").status_code == 404


def test_admin_defaults_are_narrow(
    app: FastAPI, admin_client: TestClient, db: Session, seed: Seed
) -> None:
    _staff(admin_client, db, "deputy", "admin")
    deputy = _signed_in(app, "deputy")
    # Daily club work: staff accounts, the coaches' rights (to read), deleted records.
    for path in (
        "/admin/users",
        "/api/v1/admin/users",
        "/admin/permissions",
        "/api/v1/admin/permissions",
        "/admin/trash",
    ):
        assert deputy.get(path).status_code == 200, path
    assert (
        deputy.post(
            "/api/v1/admin/users",
            json={
                "username": "coach_one",
                "display_name": "C1",
                "role": "coach",
                "password": PASSWORD,
            },
        ).status_code
        == 201
    )
    # Never: making an administrator, or anything installation-wide.
    _refused(
        deputy.post(
            "/api/v1/admin/users",
            json={
                "username": "a2",
                "display_name": "A2",
                "role": "admin",
                "password": PASSWORD,
                "email": "a2@example.com",
            },
        )
    )
    for path in (
        "/api/v1/admin/backups",
        "/admin/backups",
        RIGHTS,
        "/admin/admin-rights",
        "/api/v1/admin/modules",
        "/admin/modules",
        "/api/v1/admin/options",
        "/admin/options",
        "/api/v1/admin/interface",
        "/admin/storage",
        "/api/v1/storage",
        "/admin/exchange",
        "/api/v1/exchange/imports",
    ):
        _refused(deputy.get(path))
    _refused(deputy.post("/api/v1/admin/backups"))
    _refused(
        deputy.put(
            "/api/v1/admin/modules", json={"module": "sample", "role": "*", "enabled": False}
        )
    )
    _refused(
        deputy.put(
            "/api/v1/admin/permissions",
            json={"user_id": seed.coach.id, "resource": "report", "level": "write"},
        )
    )
    _refused(deputy.post("/api/v1/admin/trash/purge-all"))
    r = deputy.get("/api/v1/admin/modules")
    assert r.json()["message"] == "admin.rights.error.denied"
    # The tabs show only what opens.
    people = deputy.get("/admin/users").text
    assert 'href="/admin/permissions"' in people and 'href="/admin/admin-rights"' not in people
    system = deputy.get("/admin/trash").text
    assert 'href="/admin/trash"' in system and 'href="/admin/modules"' not in system
    assert 'href="/admin/backups"' not in system and 'href="/admin/audit"' in system
    assert 'href="/admin/storage"' not in system and 'href="/admin/exchange"' not in system
    assert 'href="/admin/cloud"' not in system
    # The club's audit log: to read, nothing to change there.
    for path in ("/admin/audit", "/api/v1/admin/audit"):
        assert deputy.get(path).status_code == 200, path
    assert route_right("POST", "/api/v1/admin/audit") == ("admin.audit", Level.WRITE)
    assert deputy.post("/api/v1/admin/audit").status_code in (403, 405)
    # The super-administrator has every right.
    for path in (
        "/api/v1/admin/backups",
        RIGHTS,
        "/api/v1/admin/modules",
        "/api/v1/admin/audit",
        "/admin/storage",
        "/api/v1/storage",
    ):
        assert admin_client.get(path).status_code == 200, path
    assert 'href="/admin/storage"' in admin_client.get("/admin/trash").text
    assert 'href="/admin/admin-rights"' in admin_client.get("/admin/users").text


def test_the_owner_is_never_named_in_the_settings_head_of_an_admin(
    app: FastAPI, admin_client: TestClient, db: Session, seed: Seed
) -> None:
    from app.core.settings_nav import all_tabs

    _staff(admin_client, db, "deputy", "admin")
    deputy = _signed_in(app, "deputy")
    two_fa = deputy.get("/admin/2fa")
    assert two_fa.status_code == 200
    assert "власник програми" not in two_fa.text
    assert "лише користувачам, які не є адміністраторами" in two_fa.text
    opened = 0
    for tab in all_tabs():
        r = deputy.get(tab.href)
        if r.status_code != 200 or "data-settings-head" not in r.text:
            continue
        opened += 1
        head = r.text.split("data-settings-head", 1)[1].split('id="settings-content"', 1)[0]
        assert "власник програми" not in head, tab.href
        assert "головн" not in head.lower(), tab.href
    assert opened >= 3
    # The super-administrator alone reads who may reset an administrator's two-step sign-in.
    assert "можете лише ви" in admin_client.get("/admin/2fa").text
    assert "можете лише ви" not in two_fa.text


# Texts a club administrator may read: refusals, notes and hints of shared pages.
SHOWN_TO_ADMINS = {
    "locale/uk.json": (
        "admin.rights.locked_hint",
        "admin.rights.error.superadmin_only",
        "admin.rights.error.denied",
        "admin.users.error.superadmin_only",
        "admin.users.error.superadmin",
        "admin.2fa.affects_note",
    ),
    "app/modules/dashboard/locale/uk.json": ("dashboard.first_steps.club.hint",),
    "app/modules/telegram_hub/locale/uk.json": ("telegram_hub.no_bot",),
}


def test_texts_admins_read_never_name_the_owner() -> None:
    import json

    root = Path(__file__).resolve().parents[2]
    for rel, keys in SHOWN_TO_ADMINS.items():
        texts = json.loads((root / rel).read_text(encoding="utf-8"))
        for key in keys:
            text = texts[key].lower()
            assert "власник" not in text and "головн" not in text, key
    help_page = (root / "app/core/help/content/uk/60-backups.md").read_text(encoding="utf-8")
    assert "головний адміністратор" not in help_page
    # The deleted records live in the "data" group of the settings now.
    for path in (*root.glob("app/**/locale/uk.json"), *root.glob("app/**/help/**/*.md")):
        text = path.read_text(encoding="utf-8")
        assert "Система → Видалені" not in text and "«Система» → «Видалені" not in text, path


def test_refusals_of_an_admin_name_no_one(
    app: FastAPI, admin_client: TestClient, db: Session, seed: Seed
) -> None:
    _staff(admin_client, db, "deputy", "admin")
    deputy = _signed_in(app, "deputy")
    pages = [deputy.get(p).text for p in ("/", "/admin/modules", "/admin/backups")]
    pages.append(deputy.get("/api/v1/admin/modules").text)
    for text in pages:
        assert "власник програми" not in text
        assert "головний адміністратор" not in text


def test_superadmin_widens_and_narrows_an_admin(
    app: FastAPI, admin_client: TestClient, db: Session, seed: Seed
) -> None:
    deputy_id = _staff(admin_client, db, "deputy", "admin")
    deputy = _signed_in(app, "deputy")
    listed = admin_client.get(RIGHTS).json()
    assert [r["key"] for r in listed["rights"]] == [r.key for r in ADMIN_RIGHTS]
    (person,) = listed["people"]
    assert person["id"] == deputy_id and person["own"] == []
    assert seed.admin.id not in {p["id"] for p in listed["people"]}  # never shown
    _refused(deputy.get("/api/v1/admin/modules"))
    r = admin_client.put(
        RIGHTS, json={"user_id": deputy_id, "right": "admin.modules", "level": "write"}
    )
    assert r.json() == {"level": "write"}
    assert deputy.get("/api/v1/admin/modules").status_code == 200
    r = admin_client.put(
        RIGHTS, json={"user_id": deputy_id, "right": "admin.users", "level": "none"}
    )
    assert r.status_code == 200
    _refused(deputy.get("/api/v1/admin/users"))
    # A level the right does not have, an unknown right, someone who is no administrator.
    bad = {"user_id": deputy_id, "right": "admin.audit", "level": "write"}
    assert admin_client.put(RIGHTS, json=bad).status_code == 422
    bad = {"user_id": deputy_id, "right": "admin.nothing", "level": "read"}
    assert admin_client.put(RIGHTS, json=bad).status_code == 422
    bad = {"user_id": seed.coach.id, "right": "admin.users", "level": "read"}
    assert admin_client.put(RIGHTS, json=bad).status_code == 422
    # Back to the default.
    assert admin_client.delete(f"{RIGHTS}/{deputy_id}/admin.users").json() == {"level": "write"}
    assert deputy.get("/api/v1/admin/users").status_code == 200
    # Every change is in the audit log.
    logged = db.scalars(select(AuditLog).where(AuditLog.entity_type == "permission_grant")).all()
    assert {e.action for e in logged} >= {"create", "purge"}
    # The rights are no coach's rights: the matrix neither lists nor touches them.
    matrix = admin_client.get("/api/v1/admin/permissions").json()
    assert "admin." not in str(matrix.get("grants", ""))
    # An administrator never sets them, not even their own.
    _refused(deputy.get(RIGHTS))
    _refused(
        deputy.put(RIGHTS, json={"user_id": deputy_id, "right": "admin.purge", "level": "write"})
    )


def test_admin_cannot_take_over_another_admin(
    app: FastAPI, admin_client: TestClient, db: Session, seed: Seed
) -> None:
    _staff(admin_client, db, "deputy", "admin")
    other = _staff(admin_client, db, "other", "admin")
    deputy = _signed_in(app, "deputy")
    _refused(
        deputy.post(
            f"/api/v1/admin/users/{other}/password", json={"password": "Brand-New-Pass-2026"}
        )
    )
    _refused(deputy.post(f"/api/v1/admin/users/{other}/revoke-sessions"))
    body = {
        "display_name": "Other",
        "role": "admin",
        "is_active": True,
        "email": "mine@example.com",
    }
    _refused(deputy.patch(f"/api/v1/admin/users/{other}", json=body))
    page = deputy.get(f"/admin/users/{other}").text
    assert f'action="/admin/users/{other}/password"' not in page
    # The super-administrator can.
    r = admin_client.post(
        f"/api/v1/admin/users/{other}/password", json={"password": "Brand-New-Pass-2026"}
    )
    assert r.status_code == 204, r.text


def test_admin_invitation_is_the_superadmins_to_cancel(
    app: FastAPI, admin_client: TestClient, db: Session, seed: Seed
) -> None:
    _staff(admin_client, db, "deputy", "admin")
    deputy = _signed_in(app, "deputy")
    r = admin_client.post("/api/v1/admin/invitations", json={"role": "admin"})
    assert r.status_code == 201, r.text
    inv = r.json()["id"]
    _refused(deputy.post(f"/api/v1/admin/invitations/{inv}/renew"))
    _refused(deputy.delete(f"/api/v1/admin/invitations/{inv}"))
    _refused(deputy.post(f"/admin/invitations/{inv}/revoke"))
    assert f"/admin/invitations/{inv}/revoke" not in deputy.get("/admin/users").text
    assert f"/admin/invitations/{inv}/revoke" in admin_client.get("/admin/users").text
    assert admin_client.delete(f"/api/v1/admin/invitations/{inv}").status_code == 204


# ---- a coach with the administrator's powers ---------------------------------------------


def test_coach_given_admin_powers_has_them_in_that_club_only(
    app: FastAPI, admin_client: TestClient, db: Session, seed: Seed
) -> None:
    other, _ = _club_b(db)
    coach = seed.coach
    # The same person also coaches in club B.
    db.add(UserClub(user_id=coach.id, club_id=other.id, role=Role.COACH.value))
    db.commit()
    before = _signed_in(app, "coach", "Coach-Pass-2026!")
    assert before.get("/api/v1/admin/users").status_code == 403
    r = admin_client.put(f"{RIGHTS}/people/{coach.id}", json={"enabled": True})
    assert r.status_code == 204, r.text
    # The sessions ended: the new tier applies from the next sign-in.
    assert before.get("/api/v1/auth/me").status_code == 401
    c = _signed_in(app, "coach", "Coach-Pass-2026!")
    assert c.get("/api/v1/auth/me").json()["role"] == "admin"
    assert c.get("/api/v1/admin/users").status_code == 200
    _refused(c.get("/api/v1/admin/modules"))  # the administrators' defaults
    _refused(
        c.post(
            "/api/v1/admin/users",
            json={
                "username": "x1",
                "display_name": "X",
                "role": "admin",
                "password": PASSWORD,
                "email": "x@example.com",
            },
        )
    )
    # On the users page it shows as a coach, and is listed among the administrators.
    people = {p["id"]: p for p in admin_client.get(RIGHTS).json()["people"]}
    assert people[coach.id]["role"] == "coach"
    # Club B: still a plain coach.
    membership_b = db.scalar(
        select(UserClub).where(UserClub.user_id == coach.id, UserClub.club_id == other.id)
    )
    assert membership_b is not None and membership_b.tier == Role.COACH
    # Audited.
    assert db.scalar(
        select(AuditLog).where(
            AuditLog.entity_type == "user_club",
            AuditLog.entity_id == f"{coach.id}:{seed.club.id}",
            AuditLog.action == "update",
        )
    )
    # Taken away: a coach again, and the rights given meanwhile go too.
    admin_client.put(RIGHTS, json={"user_id": coach.id, "right": "admin.audit", "level": "read"})
    assert (
        admin_client.put(f"{RIGHTS}/people/{coach.id}", json={"enabled": False}).status_code == 204
    )
    left = db.scalars(
        select(PermissionGrant).where(
            PermissionGrant.user_id == coach.id, PermissionGrant.resource.like("admin.%")
        )
    ).all()
    assert left == []
    c = _signed_in(app, "coach", "Coach-Pass-2026!")
    assert c.get("/api/v1/admin/users").status_code == 403


def test_only_superadmin_gives_admin_powers(
    app: FastAPI, admin_client: TestClient, db: Session, seed: Seed
) -> None:
    _staff(admin_client, db, "deputy", "admin")
    deputy = _signed_in(app, "deputy")
    coach = seed.coach
    _refused(deputy.put(f"{RIGHTS}/people/{coach.id}", json={"enabled": True}))
    # Only a coach-tier person; never an administrator or the super-administrator.
    r = admin_client.put(f"{RIGHTS}/people/{seed.admin.id}", json={"enabled": True})
    assert r.status_code == 422
    # The user page offers it to the super-administrator only.
    assert "data-admin-powers" in admin_client.get(f"/admin/users/{coach.id}").text
    assert "data-admin-powers" not in deputy.get(f"/admin/users/{coach.id}").text
    # A coach with the powers is an administrator for the others: hands off.
    admin_client.put(f"{RIGHTS}/people/{coach.id}", json={"enabled": True})
    pw = {"password": "Brand-New-Pass-2026"}
    _refused(deputy.post(f"/api/v1/admin/users/{coach.id}/password", json=pw))
    _refused(deputy.delete(f"/api/v1/admin/users/{coach.id}"))
    body = {"display_name": "Coach", "role": "assistant", "is_active": True}
    _refused(deputy.patch(f"/api/v1/admin/users/{coach.id}", json=body))


def test_coach_with_powers_invites_staff_until_the_powers_go(
    app: FastAPI, admin_client: TestClient, db: Session, seed: Seed
) -> None:
    coach = seed.coach
    assert (
        admin_client.put(f"{RIGHTS}/people/{coach.id}", json={"enabled": True}).status_code == 204
    )
    c = _signed_in(app, "coach", "Coach-Pass-2026!")
    tokens = []
    for _ in range(2):
        r = c.post("/api/v1/admin/invitations", json={"role": "coach"})
        assert r.status_code == 201, r.text
        tokens.append(r.json()["token"])
    with TestClient(app) as guest:
        assert guest.get(f"/api/v1/invitations/{tokens[0]}").status_code == 200
        body = {"token": tokens[0], "username": "newbie", "display_name": "N", "password": PASSWORD}
        r = guest.post("/api/v1/invitations/accept", json=body)
        assert r.status_code in (200, 201), r.text
        # The powers taken away: the staff invitations they issued are cancelled.
        r = admin_client.put(f"{RIGHTS}/people/{coach.id}", json={"enabled": False})
        assert r.status_code == 204
        gone = guest.get(f"/invite/{tokens[1]}")
        assert gone.status_code == 410 and 'data-invite-gone="revoked"' in gone.text
    revoked = db.scalars(
        select(Invitation).where(
            Invitation.created_by == coach.id, Invitation.revoked_at.is_not(None)
        )
    ).all()
    assert len(revoked) == 1


def test_a_powered_coach_never_raises_his_own_coach_levels(
    app: FastAPI, admin_client: TestClient, db: Session, seed: Seed
) -> None:
    me = seed.coach.id
    plain = _staff(admin_client, db, "plain", "coach")
    other = _staff(admin_client, db, "other", "coach")
    deputy_id = _staff(admin_client, db, "deputy", "admin")
    for person in (me, other):
        r = admin_client.put(f"{RIGHTS}/people/{person}", json={"enabled": True})
        assert r.status_code == 204, r.text
    for person in (me, deputy_id):
        body = {"user_id": person, "right": "admin.permissions", "level": "write"}
        assert admin_client.put(RIGHTS, json=body).status_code == 200
    c = _signed_in(app, "coach", "Coach-Pass-2026!")
    perms = "/api/v1/admin/permissions"

    def own_levels() -> dict[str, str]:
        db.expire_all()
        rows = db.scalars(
            select(PermissionGrant).where(
                PermissionGrant.user_id.in_((me, other)),
                PermissionGrant.resource.not_like("admin.%"),
            )
        )
        return {f"{g.user_id}:{g.resource}": g.level for g in rows}

    before = own_levels()
    # His own row and another powered coach's: the API...
    for target in (me, other):
        body = {"user_id": target, "resource": "sample.item", "level": "write"}
        _refused(c.put(perms, json=body))
        _refused(c.delete(f"{perms}/{target}/sample.item"))
        _refused(c.post(f"{perms}/{target}/reset"))
        _refused(c.post(f"{perms}/preset", json={"user_id": target, "preset": "head"}))
    # ...and the page.
    token = page_csrf(c, "/admin/permissions")
    for target in (me, other):
        form = {"user_id": target, "resource": "sample.item", "csrf_token": token}
        _refused(c.post("/admin/permissions", data={**form, "level": "write"}))
        _refused(c.post("/admin/permissions/clear", data=form))
        _refused(c.post("/admin/permissions/reset", data={"user_id": target, "csrf_token": token}))
    # The defaults of his own role apply to him too.
    _refused(
        c.put(
            "/api/v1/admin/roles/coach/permissions",
            json={"resource": "sample.item", "level": "write"},
        )
    )
    _refused(c.delete("/api/v1/admin/roles/coach/permissions/sample.item"))
    role_form = {"role": "coach", "resource": "sample.item", "csrf_token": token}
    _refused(c.post("/admin/permissions/roles", data={**role_form, "level": "write"}))
    _refused(c.post("/admin/permissions/roles/reset", data=role_form))
    assert own_levels() == before
    # A plain coach and another role's defaults stay his to change.
    body = {"user_id": plain, "resource": "sample.item", "level": "read"}
    assert c.put(perms, json=body).status_code == 204
    role = "/api/v1/admin/roles/assistant/permissions"
    assert c.put(role, json={"resource": "sample.item", "level": "read"}).status_code == 200
    # An ordinary administrator edits a plain coach, never a powered one.
    deputy = _signed_in(app, "deputy")
    body = {"user_id": plain, "resource": "sample.item", "level": "write"}
    assert deputy.put(perms, json=body).status_code == 204
    _refused(deputy.put(perms, json={**body, "user_id": me}))
    # The super-administrator edits everybody, and every role's defaults.
    for target in (me, other, plain):
        body = {"user_id": target, "resource": "sample.item", "level": "write"}
        assert admin_client.put(perms, json=body).status_code == 204, target
        assert admin_client.post(f"{perms}/{target}/reset").status_code == 204
    r = admin_client.put(
        "/api/v1/admin/roles/coach/permissions", json={"resource": "sample.item", "level": "read"}
    )
    assert r.status_code == 200


def test_a_demoted_admin_loses_their_admin_rights(
    app: FastAPI, admin_client: TestClient, db: Session, seed: Seed
) -> None:
    deputy = _staff(admin_client, db, "deputy", "admin")
    for key in ("admin.modules", "admin.purge"):
        r = admin_client.put(RIGHTS, json={"user_id": deputy, "right": key, "level": "write"})
        assert r.status_code == 200, r.text
    body = {"display_name": "Deputy", "role": "coach", "is_active": True}
    assert admin_client.patch(f"/api/v1/admin/users/{deputy}", json=body).status_code == 200
    left = db.scalars(
        select(PermissionGrant).where(
            PermissionGrant.user_id == deputy, PermissionGrant.resource.like("admin.%")
        )
    ).all()
    assert left == []
    dropped = db.scalars(
        select(AuditLog).where(
            AuditLog.entity_type == "permission_grant", AuditLog.action == "purge"
        )
    ).all()
    assert len(dropped) == 2  # one entry per removed right
    # The powers given later start from the defaults.
    assert admin_client.put(f"{RIGHTS}/people/{deputy}", json={"enabled": True}).status_code == 204
    person = {p["id"]: p for p in admin_client.get(RIGHTS).json()["people"]}[deputy]
    assert person["own"] == []
    assert person["levels"]["admin.modules"] == "none"
    assert person["levels"]["admin.purge"] == "none"
    c = _signed_in(app, "deputy")
    _refused(c.get("/api/v1/admin/modules"))


def test_role_leaving_the_coach_tier_drops_the_powers_levels(
    app: FastAPI, admin_client: TestClient, db: Session, seed: Seed
) -> None:
    coach = _staff(admin_client, db, "trainer", "coach")
    assert admin_client.put(f"{RIGHTS}/people/{coach}", json={"enabled": True}).status_code == 204

    def give() -> None:
        r = admin_client.put(
            RIGHTS, json={"user_id": coach, "right": "admin.modules", "level": "write"}
        )
        assert r.status_code == 200, r.text

    def own() -> list[PermissionGrant]:
        db.expire_all()
        return list(
            db.scalars(
                select(PermissionGrant).where(
                    PermissionGrant.user_id == coach, PermissionGrant.resource.like("admin.%")
                )
            )
        )

    give()
    # Made an administrator: the powers' flag goes and its levels with it.
    body = {"display_name": "Trainer", "role": "admin", "is_active": True}
    assert admin_client.patch(f"/api/v1/admin/users/{coach}", json=body).status_code == 200
    assert own() == []
    assert db.scalar(
        select(AuditLog).where(
            AuditLog.entity_type == "permission_grant", AuditLog.action == "purge"
        )
    )
    # A cabinet role, set from code: the same.
    body = {"display_name": "Trainer", "role": "coach", "is_active": True}
    assert admin_client.patch(f"/api/v1/admin/users/{coach}", json=body).status_code == 200
    assert admin_client.put(f"{RIGHTS}/people/{coach}", json={"enabled": True}).status_code == 204
    give()
    membership = db.get(UserClub, (coach, seed.club.id))
    assert membership is not None
    membership.set_club_role("athlete")
    db.commit()
    assert own() == [] and not membership.admin_rights
    # Back to coach and given the powers again: the defaults, not the old levels.
    membership.set_club_role("coach")
    db.commit()
    assert admin_client.put(f"{RIGHTS}/people/{coach}", json={"enabled": True}).status_code == 204
    person = {p["id"]: p for p in admin_client.get(RIGHTS).json()["people"]}[coach]
    assert person["own"] == []
    assert person["levels"]["admin.modules"] == "none"


# ---- the map of the admin area -----------------------------------------------------------


def _routes(app: FastAPI) -> list[tuple[str, set[str], set[str]]]:
    """(path, methods, names of every dependency) of each route, those of included
    routers too (``app.routes`` holds those as one entry each)."""

    def names(dependant: Any, acc: set[str]) -> set[str]:
        for sub in dependant.dependencies:
            acc.add(getattr(sub.call, "__name__", ""))
            names(sub, acc)
        return acc

    out = []
    for route in app.routes:
        contexts = (
            route.effective_route_contexts()
            if hasattr(route, "effective_route_contexts")
            else [route]
        )
        for ctx in contexts:
            dependant = getattr(ctx, "dependant", None)
            if dependant is None:
                continue
            path = getattr(ctx, "path_format", None) or ctx.path
            out.append((path, set(ctx.methods or ()), names(dependant, set())))
    return out


# Admin pages of modules that check only "an administrator" (the club's reference data)
# or the super-administrator themselves. A new one has to be named here or get a right.
# The settings pages of modules that reach outside the club's data need ``admin.options``
# (``module_area_right``) and those about the whole installation the super-administrator
# (``module_superadmin_only``), checked where the module routers are mounted.
OUTSIDE_THE_RIGHTS = (
    "/admin/age-groups",
    "/admin/changes",
    "/admin/coaches",
    "/admin/disciplines",
    "/admin/federations",
    "/admin/member-clubs",
    "/admin/membership-plans",
    "/admin/ranks",
    "/admin/weight-categories",
    "/api/v1/admin/storage-location",
)


def test_every_admin_route_names_its_right(app: FastAPI) -> None:
    """A route behind the admin area's check must say which right opens it (unnamed ones
    are the super-administrator's alone, which is safe but rarely meant), and an admin
    path without the check must be one of those known to be outside the rights."""
    routes = _routes(app)
    gated = [r for r in routes if "require_admin_area" in r[2]]
    assert len(gated) > 50  # the walk sees the included routers
    unnamed = []
    for path, methods, _ in gated:
        for method in methods:
            try:
                route_right(method, path)
            except UnknownAdminPath:
                unnamed.append((method, path))
    assert unnamed == []
    ungated = sorted(
        path
        for path, methods, deps in routes
        if (path.startswith("/admin") or path.startswith("/api/v1/admin"))
        and "require_admin_area" not in deps
        and not (
            "require_module_area" in deps
            and (
                module_superadmin_only(path)
                or all(module_area_right(m, path) is not None for m in methods)
            )
        )
        and not any(path == p or path.startswith(p + "/") for p in OUTSIDE_THE_RIGHTS)
    )
    assert ungated == []
    # Every module settings prefix still names a route that has the check.
    for prefix in (*(p for p, _, _ in MODULE_AREAS), *MODULE_SUPERADMIN_AREAS):
        assert any(
            (path == prefix or path.startswith(prefix + "/")) and "require_module_area" in deps
            for path, _, deps in routes
        ), prefix


def test_module_settings_need_the_options_right(
    app: FastAPI, admin_client: TestClient, db: Session, seed: Seed
) -> None:
    deputy_id = _staff(admin_client, db, "deputy", "admin")
    deputy = _signed_in(app, "deputy")
    reads = (
        "/admin/cloud",
        "/api/v1/cloud/settings",
        "/admin/telegram",
        "/api/v1/telegram/status",
        "/admin/club-mail",
        "/api/v1/notifications/club-mail",
        "/admin/notifications",
        "/api/v1/notifications/destinations",
        "/admin/attendance-devices",
        "/api/v1/attendance/devices",
        "/admin/exchange",
        "/api/v1/exchange/imports",
    )
    for path in reads:
        assert admin_client.get(path).status_code != 403, path
        r = deputy.get(path)
        assert r.status_code == 403, path
    # The cloud: connecting it, its settings, sending everything up.
    _refused(deputy.put("/api/v1/cloud/settings", json={}))
    _refused(deputy.post("/api/v1/cloud/connect"))
    _refused(deputy.post("/api/v1/cloud/areas/documents/upload-all"))
    _refused(deputy.post("/admin/cloud/disconnect"))
    # Business pages of modules stay open.
    assert deputy.get("/admin/disciplines").status_code == 200
    # Only what opens is listed: the super-administrator sees every settings tab.
    tabs = {p for p in reads if p.startswith("/admin/")}

    def listed(actor: Actor) -> set[str]:
        db.expire_all()
        return {t.href for t in build_admin_tabs(db, actor)}

    owner = Actor(seed.admin.id, None, seed.club.id, Role.ADMIN, is_superadmin=True)
    as_deputy = Actor(deputy_id, None, seed.club.id, Role.ADMIN)
    assert tabs <= listed(owner) and "/admin/storage" in listed(owner)
    assert not tabs & listed(as_deputy) and "/admin/disciplines" in listed(as_deputy)
    assert "/admin/notifications" not in deputy.get("/admin/disciplines").text  # no group
    # The super-administrator gives the right: the pages open.
    r = admin_client.put(
        RIGHTS, json={"user_id": deputy_id, "right": "admin.options", "level": "read"}
    )
    assert r.status_code == 200
    for path in reads:
        assert deputy.get(path).status_code != 403, path
    system = deputy.get("/admin/trash").text
    assert 'href="/admin/exchange"' in system and 'href="/admin/cloud"' in system
    assert tabs <= listed(as_deputy) and "/admin/storage" not in listed(as_deputy)
    _refused(deputy.put("/api/v1/cloud/settings", json={}))  # reading is not changing
    admin_client.put(
        RIGHTS, json={"user_id": deputy_id, "right": "admin.options", "level": "write"}
    )
    assert deputy.put("/api/v1/cloud/settings", json={}).status_code != 403
    # Whatever rights an administrator holds, the disk stays the super-administrator's.
    for right in ADMIN_RIGHTS:
        level = right.levels[-1].value
        r = admin_client.put(
            RIGHTS, json={"user_id": deputy_id, "right": right.key, "level": level}
        )
        assert r.status_code == 200, right.key
    assert "/admin/storage" not in listed(as_deputy)
    for path in ("/admin/storage", "/admin/storage/", "/api/v1/storage", "/api/v1/storage/"):
        assert deputy.get(path).status_code in (403, 404), path


def test_notification_status_needs_the_options_right(
    app: FastAPI, admin_client: TestClient, coach_client: TestClient, db: Session, seed: Seed
) -> None:
    deputy_id = _staff(admin_client, db, "deputy", "admin")
    deputy = _signed_in(app, "deputy")
    status = "/api/v1/notifications/status"
    assert admin_client.get(status).status_code == 200
    _refused(deputy.get(status))
    # The staff member's own inbox and preferences are no settings.
    own = ("/api/v1/notifications", "/api/v1/notifications/unread-count")
    for path in (*own, "/api/v1/notifications/preferences"):
        assert deputy.get(path).status_code == 200, path
        assert coach_client.get(path).status_code == 200, path
    assert coach_client.post("/api/v1/notifications/read-all").status_code == 200
    r = admin_client.put(
        RIGHTS, json={"user_id": deputy_id, "right": "admin.options", "level": "read"}
    )
    assert r.status_code == 200
    assert deputy.get(status).status_code == 200


def test_module_area_map() -> None:
    assert module_area_right("GET", "/admin/cloud") == ("admin.options", Level.READ)
    assert module_area_right("POST", "/admin/cloud/settings") == ("admin.options", Level.WRITE)
    # Any staff member's status of a file is no setting; restoring one is.
    assert module_area_right("GET", "/api/v1/cloud/objects") is None
    restore = module_area_right("POST", "/api/v1/cloud/objects/x/restore")
    assert restore == ("admin.options", Level.WRITE)
    assert module_area_right("GET", "/api/v1/notifications/rules") is None
    status = module_area_right("GET", "/api/v1/notifications/status")
    assert status == ("admin.options", Level.READ)
    assert module_area_right("GET", "/api/v1/notifications/unread-count") is None
    assert module_area_right("GET", "/admin/disciplines") is None
    # The data exchange page: reading opens it, anything else writes.
    assert module_area_right("GET", "/admin/exchange") == ("admin.options", Level.READ)
    assert module_area_right("POST", "/admin/exchange") == ("admin.options", Level.WRITE)
    assert module_area_right("GET", "/api/v1/exchange/installation") is None  # staff's
    # The disk and the backups' sizes are the whole installation's.
    assert module_superadmin_only("/admin/storage") and module_superadmin_only("/api/v1/storage")
    assert not module_superadmin_only("/api/v1/admin/storage-location")


def test_purging_needs_its_own_right() -> None:
    write = route_right("POST", "/admin/trash/x/1/restore")
    assert write is not None and write[0] == "admin.trash"
    assert route_right("POST", "/admin/trash/purge-all") == ("admin.purge", write[1])
    assert route_right("DELETE", "/api/v1/admin/trash/athlete/X") == ("admin.purge", write[1])


def test_purging_an_athlete_from_the_profile_needs_the_right(
    app: FastAPI, admin_client: TestClient, db: Session, seed: Seed
) -> None:
    deputy_id = _staff(admin_client, db, "deputy", "admin")
    deputy = _signed_in(app, "deputy")
    gone = athlete(admin_client, "Purged", None)
    assert admin_client.delete(f"/api/v1/athletes/{gone}").status_code == 204
    # The default leaves records for good to the super-administrator.
    assert 'name="confirm_name"' not in deputy.get(f"/athletes/{gone}").text
    _refused(deputy.post(f"/athletes/{gone}/purge", data={"confirm_name": "Purged"}))
    assert deputy.get(f"/athletes/{gone}").status_code == 200  # still there
    admin_client.put(RIGHTS, json={"user_id": deputy_id, "right": "admin.purge", "level": "write"})
    assert 'name="confirm_name"' in deputy.get(f"/athletes/{gone}").text
    r = deputy.post(
        f"/athletes/{gone}/purge", data={"confirm_name": "Purged"}, follow_redirects=False
    )
    assert r.status_code == 303, r.text
    db.expire_all()
    assert db.get(Athlete, gone) is None


def test_no_module_resource_is_an_admin_right(app: FastAPI) -> None:
    assert resources.all()
    assert not [r.key for r in resources.all() if r.key.startswith("admin.")]


# ---- the migration -----------------------------------------------------------------------


def test_migration_keeps_what_existing_admins_had(tmp_path: Path) -> None:
    settings = make_settings(tmp_path)
    settings.ensure_dirs()
    cfg = migrate.alembic_config(settings)
    cfg.attributes["no_logging"] = True
    path = Path(str(cfg.get_main_option("sqlalchemy.url")).removeprefix("sqlite:///"))
    command.upgrade(cfg, "heads")
    command.downgrade(cfg, "core@core_0012")
    with sqlite3.connect(path) as c:
        assert "admin_rights" not in {r[1] for r in c.execute('PRAGMA table_info("user_club")')}
        _insert(c, "club", id="C1", name="Club", slug="club")
        for uid, superadmin in (("U_ROOT", 1), ("U_ADMIN", 0), ("U_COACH", 0)):
            _insert(c, "user", id=uid, username=uid.lower(), is_superadmin=superadmin)
        for uid, role in (("U_ROOT", "admin"), ("U_ADMIN", "admin"), ("U_COACH", "coach")):
            _insert(c, "user_club", user_id=uid, club_id="C1", role=role, club_role=role)
        _insert(
            c,
            "permission_grant",
            id="G1",
            club_id="C1",
            user_id="U_ADMIN",
            resource="admin.purge",
            level="none",
        )
    command.upgrade(cfg, "heads")
    with sqlite3.connect(path) as c:
        grants = {
            (u, r): lv
            for u, r, lv in c.execute(
                "SELECT user_id, resource, level FROM permission_grant"
                " WHERE resource LIKE 'admin.%'"
            )
        }
        flags = set(c.execute("SELECT user_id, admin_rights FROM user_club"))
    assert flags == {("U_ROOT", 0), ("U_ADMIN", 0), ("U_COACH", 0)}
    assert grants == {
        ("U_ADMIN", "admin.permissions"): "write",
        ("U_ADMIN", "admin.interface"): "write",
        ("U_ADMIN", "admin.modules"): "write",
        ("U_ADMIN", "admin.options"): "write",
        ("U_ADMIN", "admin.purge"): "none",  # a level already set stays
    }
    # Whatever is left out has a default that is already the widest level.
    widest = {r.key: r.levels[-1] for r in ADMIN_RIGHTS}
    for r in ADMIN_RIGHTS:
        if ("U_ADMIN", r.key) not in grants:
            assert r.default == widest[r.key], r.key
    command.downgrade(cfg, "core@core_0012")
    with sqlite3.connect(path) as c:
        assert c.execute(
            "SELECT COUNT(*) FROM permission_grant WHERE resource LIKE 'admin.%'"
        ).fetchone() == (0,)


def test_rights_page_and_powers_form(
    app: FastAPI, admin_client: TestClient, db: Session, seed: Seed
) -> None:
    deputy_id = _staff(admin_client, db, "deputy", "admin")
    page = admin_client.get("/admin/admin-rights")
    assert page.status_code == 200
    assert f'data-person="{deputy_id}"' in page.text and 'data-right="admin.purge"' in page.text
    token = page_csrf(admin_client, "/admin/admin-rights")
    cell = {"user_id": deputy_id, "resource": "admin.purge", "csrf_token": token}
    r = admin_client.post("/admin/admin-rights", data={**cell, "level": "write"})
    assert r.status_code == 200 and "data-marked" in r.text
    r = admin_client.post("/admin/admin-rights/clear", data=cell)
    assert r.status_code == 200 and "data-marked" not in r.text
    # The powers form of the user page.
    token = page_csrf(admin_client, f"/admin/users/{seed.coach.id}")
    r = admin_client.post(
        f"/admin/admin-rights/people/{seed.coach.id}",
        data={"enabled": "true", "csrf_token": token},
        follow_redirects=False,
    )
    assert r.status_code == 303
    assert f'data-person="{seed.coach.id}"' in admin_client.get("/admin/admin-rights").text
