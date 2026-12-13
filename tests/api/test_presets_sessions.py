"""Item 4 of the roadmap: ready-made permission sets for coaches, and the list of the
user's own sessions with "sign out everywhere"."""

from __future__ import annotations

from collections.abc import Iterator

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.auth.service import describe_user_agent
from app.core.models import AuditLog, UserSession
from app.core.rbac.permissions import Level, Resource
from app.core.rbac.presets import PRESETS, Preset, level_for
from tests.conftest import ADMIN_PASSWORD, COACH_PASSWORD, Seed, page_csrf, web_login

CHROME_WINDOWS = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) "
    "Chrome/131.0.0.0 Safari/537.36"
)
SAFARI_IPHONE = (
    "Mozilla/5.0 (iPhone; CPU iPhone OS 18_1 like Mac OS X) AppleWebKit/605.1.15 "
    "(KHTML, like Gecko) Version/18.1 Mobile/15E148 Safari/604.1"
)


@pytest.fixture
def phone(app: FastAPI, seed: Seed) -> Iterator[TestClient]:
    """The coach signed in a second time, from a phone."""
    with TestClient(app, headers={"User-Agent": SAFARI_IPHONE}) as c:
        web_login(c, "coach", COACH_PASSWORD)
        yield c


@pytest.fixture
def laptop(app: FastAPI, seed: Seed) -> Iterator[TestClient]:
    with TestClient(app, headers={"User-Agent": CHROME_WINDOWS}) as c:
        web_login(c, "coach", COACH_PASSWORD)
        yield c


# ---- sessions ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("agent", "expected"),
    [
        (CHROME_WINDOWS, "Chrome, Windows"),
        (SAFARI_IPHONE, "Safari, iPhone"),
        (
            "Mozilla/5.0 (X11; Linux x86_64; rv:133.0) Gecko/20100101 Firefox/133.0",
            "Firefox, Linux",
        ),
        (CHROME_WINDOWS + " Edg/131.0.0.0", "Edge, Windows"),
        ("curl/8.5.0", ""),
        (None, ""),
    ],
)
def test_describe_user_agent(agent: str | None, expected: str) -> None:
    assert describe_user_agent(agent) == expected


def test_user_sees_own_sessions_and_ends_another_one(
    laptop: TestClient, phone: TestClient, admin_client: TestClient
) -> None:
    rows = laptop.get("/api/v1/auth/sessions").json()
    assert {r["device"] for r in rows} == {"Chrome, Windows", "Safari, iPhone"}
    assert [r["current"] for r in rows].count(True) == 1
    current = next(r for r in rows if r["current"])
    other = next(r for r in rows if not r["current"])
    assert current["device"] == "Chrome, Windows" and len(other["id"]) == 16
    # The page lists both and offers to end only the other one.
    html = laptop.get("/account/password").text
    assert html.count("data-session=") == 2
    assert f'action="/account/sessions/{other["id"]}/revoke"' in html
    assert f'action="/account/sessions/{current["id"]}/revoke"' not in html
    # Somebody else's session and the current one cannot be ended this way.
    foreign = admin_client.get("/api/v1/auth/sessions").json()[0]["id"]
    assert laptop.delete(f"/api/v1/auth/sessions/{foreign}").status_code == 404
    assert laptop.delete(f"/api/v1/auth/sessions/{current['id']}").status_code == 404
    assert admin_client.get("/api/v1/auth/me").status_code == 200
    # Ending the phone's session signs the phone out at once.
    assert laptop.delete(f"/api/v1/auth/sessions/{other['id']}").status_code == 204
    assert phone.get("/api/v1/auth/me").status_code == 401
    assert laptop.get("/api/v1/auth/me").status_code == 200
    assert laptop.delete(f"/api/v1/auth/sessions/{other['id']}").status_code == 404
    assert len(laptop.get("/api/v1/auth/sessions").json()) == 1


def test_sign_out_everywhere_else(
    laptop: TestClient, phone: TestClient, coach_client: TestClient, db: Session, seed: Seed
) -> None:
    assert len(laptop.get("/api/v1/auth/sessions").json()) == 3
    token = page_csrf(laptop, "/account/password")
    r = laptop.post(
        "/account/sessions/revoke-others", data={"csrf_token": token}, follow_redirects=False
    )
    assert r.status_code == 303
    assert phone.get("/api/v1/auth/me").status_code == 401
    assert coach_client.get("/api/v1/auth/me").status_code == 401
    assert laptop.get("/api/v1/auth/me").status_code == 200
    assert laptop.post("/api/v1/auth/sessions/revoke-others").json() == {"revoked": 0}
    entries = db.scalars(
        select(AuditLog).where(
            AuditLog.action == "session_revoked", AuditLog.entity_id == seed.coach.id
        )
    ).all()
    assert [e.summary for e in entries] == ["others=2"]


def test_session_remembers_ip_and_agent_but_not_more(laptop: TestClient, db: Session) -> None:
    sess = db.scalars(select(UserSession)).one()
    assert sess.ip and sess.user_agent == CHROME_WINDOWS
    # The API shows only the public part of the id, never the stored hash.
    row = laptop.get("/api/v1/auth/sessions").json()[0]
    assert row["id"] == sess.id[:16] and sess.id not in str(row)


def test_admin_signs_a_user_out_everywhere(
    admin_client: TestClient, laptop: TestClient, phone: TestClient, seed: Seed
) -> None:
    page = admin_client.get(f"/admin/users/{seed.coach.id}").text
    assert "data-revoke-sessions" in page and "data-revoke-sessions disabled" not in page
    r = admin_client.post(f"/api/v1/admin/users/{seed.coach.id}/revoke-sessions")
    assert r.status_code == 200 and r.json() == {"revoked": 2}
    assert laptop.get("/api/v1/auth/me").status_code == 401
    assert phone.get("/api/v1/auth/me").status_code == 401
    assert "data-revoke-sessions disabled" in admin_client.get(f"/admin/users/{seed.coach.id}").text
    # Own sessions end from "password and security", not here; coaches cannot do it at all.
    own = admin_client.post(f"/api/v1/admin/users/{seed.admin.id}/revoke-sessions")
    assert own.status_code == 422
    assert admin_client.post("/api/v1/admin/users/nope/revoke-sessions").status_code == 404


def test_coach_cannot_revoke_other_users_sessions(coach_client: TestClient, seed: Seed) -> None:
    r = coach_client.post(f"/api/v1/admin/users/{seed.admin.id}/revoke-sessions")
    assert r.status_code == 403


# ---- permission presets -----------------------------------------------------------------


def test_preset_levels_are_clamped_to_the_resource() -> None:
    proposing = Preset("x", Level.PROPOSE)
    assert level_for(proposing, Resource("a", "a", "m")) == Level.PROPOSE
    assert level_for(proposing, Resource("a", "a", "m", supports_propose=False)) == Level.READ
    assert [p.key for p in PRESETS] == ["none", "viewer", "assistant", "coach", "head"]


def _levels(admin: TestClient, seed: Seed) -> dict[str, str]:
    coaches = admin.get("/api/v1/admin/permissions").json()["coaches"]
    return dict(next(c for c in coaches if c["id"] == seed.coach.id)["levels"])


def test_apply_preset_replaces_all_levels(
    admin_client: TestClient, seed: Seed, db: Session
) -> None:
    expected = {
        p["key"]: p["levels"] for p in admin_client.get("/api/v1/admin/permissions/presets").json()
    }
    assert set(expected) == {"none", "viewer", "assistant", "coach", "head"}
    assert set(expected["none"].values()) == {"none"}
    # No preset hands out the things an administrator should grant on purpose.
    for key in ("viewer", "assistant", "coach"):
        for resource in (
            "athlete.identity",
            "membership.payment",
            "mail",
            "cloud",
            "exchange",
            "athlete.share",
        ):
            assert expected[key].get(resource, "none") == "none", (key, resource)
    assert expected["coach"]["attendance"] == "write"
    assert expected["coach"]["athlete.core"] == "propose"
    assert expected["assistant"]["attendance"] == "write"
    assert expected["assistant"]["medical"] == "none"
    assert expected["head"]["athlete.identity"] == "write"

    body = {"user_id": seed.coach.id, "preset": "coach"}
    r = admin_client.post("/api/v1/admin/permissions/preset", json=body)
    assert r.status_code == 200 and r.json() == expected["coach"]
    assert _levels(admin_client, seed) == expected["coach"]
    # A later preset replaces everything, including levels the first one granted.
    body["preset"] = "assistant"
    assert admin_client.post("/api/v1/admin/permissions/preset", json=body).status_code == 200
    assert _levels(admin_client, seed) == expected["assistant"]
    body["preset"] = "none"
    assert admin_client.post("/api/v1/admin/permissions/preset", json=body).status_code == 200
    assert set(_levels(admin_client, seed).values()) == {"none"}
    names = db.scalars(
        select(AuditLog.summary)
        .where(AuditLog.action == "permission_preset", AuditLog.entity_id == seed.coach.id)
        .order_by(AuditLog.created_at)
    ).all()
    assert list(names) == ["coach", "assistant", "none"]


def test_preset_validation_and_rights(
    admin_client: TestClient, coach_client: TestClient, seed: Seed
) -> None:
    url = "/api/v1/admin/permissions/preset"
    assert admin_client.post(url, json={"user_id": seed.coach.id, "preset": "x"}).status_code == 422
    # Only coaches have a matrix.
    assert (
        admin_client.post(url, json={"user_id": seed.admin.id, "preset": "coach"}).status_code
        == 422
    )
    assert (
        coach_client.post(url, json={"user_id": seed.coach.id, "preset": "head"}).status_code == 403
    )
    assert coach_client.get("/api/v1/admin/permissions/presets").status_code == 403


def test_preset_form_on_the_matrix_page(admin_client: TestClient, seed: Seed) -> None:
    page = admin_client.get("/admin/permissions").text
    assert "data-presets" in page and 'value="assistant"' in page
    token = page_csrf(admin_client, "/admin/permissions")
    r = admin_client.post(
        "/admin/permissions/preset",
        data={"user_id": seed.coach.id, "preset": "viewer", "csrf_token": token},
        follow_redirects=False,
    )
    assert r.status_code == 303 and r.headers["location"] == "/admin/permissions"
    assert "write" not in set(_levels(admin_client, seed).values())
    assert ADMIN_PASSWORD  # the admin stays signed in
    assert admin_client.get("/api/v1/auth/me").status_code == 200


def test_preset_also_replaces_grants_that_are_not_in_the_matrix(
    admin_client: TestClient, seed: Seed, db: Session
) -> None:
    """A grant for a module that is switched off (or gone) must not survive a preset and
    come back when the module returns."""
    from app.core.models import PermissionGrant

    def grant(resource: str) -> None:
        db.add(
            PermissionGrant(
                club_id=seed.club.id, user_id=seed.coach.id, resource=resource, level="write"
            )
        )

    grant("ghost.resource")
    grant("medical")
    db.commit()
    from tests.api.conftest_b import disable_module

    disable_module(admin_client, "medical")
    body = {"user_id": seed.coach.id, "preset": "assistant"}
    assert admin_client.post("/api/v1/admin/permissions/preset", json=body).status_code == 200
    db.expire_all()
    levels = {
        g.resource: g.level
        for g in db.scalars(select(PermissionGrant).where(PermissionGrant.user_id == seed.coach.id))
    }
    assert levels["ghost.resource"] == "none" and levels["medical"] == "none"
    assert levels["attendance"] == "write"


def test_pending_sessions_are_not_listed(laptop: TestClient, db: Session, seed: Seed) -> None:
    from datetime import timedelta

    from app.core.db import utcnow

    now = utcnow()
    db.add(
        UserSession(
            id="f" * 64,
            user_id=seed.coach.id,
            club_id=seed.club.id,
            csrf_token="x",
            created_at=now,
            expires_at=now + timedelta(minutes=5),
            last_seen_at=now,
            pending_2fa=True,
        )
    )
    db.commit()
    assert len(laptop.get("/api/v1/auth/sessions").json()) == 1
    assert laptop.get("/account/password").text.count("data-session=") == 1


def test_plain_admin_cannot_sign_the_super_admin_out(
    app: FastAPI, db: Session, seed: Seed, admin_client: TestClient
) -> None:
    from app.core.models import Role
    from tests.conftest import add_user

    add_user(db, seed.club, "admin2", "Second-Admin-2026", Role.ADMIN)
    with TestClient(app) as second:
        web_login(second, "admin2", "Second-Admin-2026")
        r = second.post(f"/api/v1/admin/users/{seed.admin.id}/revoke-sessions")
        assert r.status_code == 422
        assert admin_client.get("/api/v1/auth/me").status_code == 200
        # The other way round is allowed.
        admin2 = second.get("/api/v1/auth/me").json()["id"]
        assert admin_client.post(f"/api/v1/admin/users/{admin2}/revoke-sessions").json() == {
            "revoked": 1
        }
        assert second.get("/api/v1/auth/me").status_code == 401
