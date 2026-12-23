"""Authentication, sessions, CSRF, lockout, forced password change, error pages."""

from __future__ import annotations

import re

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.auth import service as auth_service
from app.core.models import AuditLog, Role
from tests.conftest import ADMIN_PASSWORD, Seed, add_user, clock_was_ahead, page_csrf, web_login


def test_pages_require_login(client: TestClient, seed: Seed) -> None:
    r = client.get("/admin/users", follow_redirects=False)
    assert r.status_code == 303
    assert r.headers["location"] == "/login?next=/admin/users"
    assert client.get("/api/v1/auth/me").status_code == 401


def test_web_login_sets_secure_session(client: TestClient, seed: Seed) -> None:
    web_login(client, "Admin ", ADMIN_PASSWORD)  # usernames are normalised
    r = client.get("/")
    assert r.status_code == 200
    assert "Test Club" in r.text
    assert r.headers["cache-control"] == "no-store"
    assert "frame-ancestors 'none'" in r.headers["content-security-policy"]


def test_login_failure_rerenders_form(client: TestClient, seed: Seed) -> None:
    token = page_csrf(client)
    r = client.post("/login", data={"username": "admin", "password": "nope", "csrf_token": token})
    assert r.status_code == 400
    assert 'name="username"' in r.text
    assert "scm_session" not in client.cookies


def test_open_redirect_is_blocked(client: TestClient, seed: Seed) -> None:
    token = page_csrf(client)
    r = client.post(
        "/login",
        data={
            "username": "admin",
            "password": ADMIN_PASSWORD,
            "csrf_token": token,
            "next": "//evil.example",
        },
        follow_redirects=False,
    )
    assert r.headers["location"] == "/"


def test_login_requires_csrf(client: TestClient, seed: Seed) -> None:
    client.get("/login")
    r = client.post("/login", data={"username": "admin", "password": ADMIN_PASSWORD})
    assert r.status_code == 403


def test_api_login_and_csrf_for_mutations(client: TestClient, seed: Seed) -> None:
    r = client.post("/api/v1/auth/login", json={"username": "admin", "password": ADMIN_PASSWORD})
    assert r.status_code == 200
    me = client.get("/api/v1/auth/me").json()
    assert me["role"] == "admin"
    assert me["club"]["name"] == "Test Club"
    assert me["permissions"]["sample.item"] == "write"
    body = {"user_id": seed.coach.id, "resource": "sample.item", "level": "read"}
    assert client.put("/api/v1/admin/permissions", json=body).status_code == 403
    r = client.put(
        "/api/v1/admin/permissions", json=body, headers={"X-CSRF-Token": me["csrf_token"]}
    )
    assert r.status_code == 204


def test_lockout_after_repeated_failures(
    client: TestClient, seed: Seed, db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    for _ in range(5):
        r = client.post("/api/v1/auth/login", json={"username": "admin", "password": "bad"})
        assert r.json()["code"] == "auth.login.invalid"
    r = client.post("/api/v1/auth/login", json={"username": "admin", "password": ADMIN_PASSWORD})
    assert r.status_code == 400
    assert r.json()["code"] == "auth.login.locked"
    actions = list(db.scalars(select(AuditLog.action)))
    assert actions.count("login_failed") == 5
    assert "login_locked" in actions
    # The failures were written by a clock that was ahead: they lock nobody out now.
    clock_was_ahead(monkeypatch, auth_service)
    r = client.post("/api/v1/auth/login", json={"username": "admin", "password": ADMIN_PASSWORD})
    assert r.status_code == 200


def test_logout_invalidates_session(admin_client: TestClient) -> None:
    r = admin_client.post("/logout", follow_redirects=False)
    assert r.status_code == 303
    assert admin_client.get("/api/v1/auth/me").status_code == 401


def test_temporary_password_forces_change(client: TestClient, seed: Seed, db: Session) -> None:
    add_user(db, seed.club, "newbie", "Lelek-Chaika-58", Role.COACH, must_change=True)
    web_login(client, "newbie", "Lelek-Chaika-58")
    r = client.get("/", follow_redirects=False)
    assert r.headers["location"] == "/account/password"
    assert client.get("/api/v1/auth/me").json()["must_change_password"] is True

    r = client.post(
        "/account/password",
        data={
            "current_password": "Lelek-Chaika-58",
            "new_password": "Brand-New-Pass-77",
            "confirm_password": "Brand-New-Pass-77",
        },
        follow_redirects=False,
    )
    assert r.status_code == 303
    assert client.get("/", follow_redirects=False).status_code == 200


def test_password_change_rejects_weak_and_wrong(admin_client: TestClient) -> None:
    def change(current: str, new: str) -> int:
        return admin_client.post(
            "/api/v1/auth/password", json={"current_password": current, "new_password": new}
        ).status_code

    assert change("wrong-password", "Another-Good-Pass-1") == 400
    assert change(ADMIN_PASSWORD, "short") == 400
    assert change(ADMIN_PASSWORD, "Another-Good-Pass-1") == 204


def test_password_form_marks_the_field_the_error_is_about(admin_client: TestClient) -> None:
    def invalid(current: str, new: str, confirm: str) -> list[str]:
        r = admin_client.post(
            "/account/password",
            data={"current_password": current, "new_password": new, "confirm_password": confirm},
        )
        assert r.status_code == 400
        # The summary has an id and the invalid field is described by it.
        assert 'id="password-errors"' in r.text
        described = re.findall(r'id="(f-[a-z]+)"[^>]*aria-describedby="([^"]*)"', r.text)
        bad = re.findall(r'id="(f-[a-z]+)"[^>]*aria-invalid="true"', r.text)
        for field, ids in described:
            if field in ("f-current", "f-new", "f-confirm"):
                assert ("password-errors" in ids.split()) == (field in bad), (field, ids)
        if "f-new" in bad:
            assert ("f-new", "f-new-rules password-errors") in described
        return bad

    assert invalid("wrong-password", "Another-Good-Pass-1", "Another-Good-Pass-1") == ["f-current"]
    assert invalid(ADMIN_PASSWORD, "Another-Good-Pass-1", "Another-Good-Pass-2") == ["f-confirm"]
    assert invalid(ADMIN_PASSWORD, "short", "short") == ["f-new"]


def test_tampered_form_gets_html_error_not_json(admin_client: TestClient, seed: Seed) -> None:
    r = admin_client.post("/admin/permissions", data={"user_id": seed.coach.id})
    assert r.status_code == 400
    assert r.headers["content-type"].startswith("text/html")


def test_unknown_page_is_html_404(admin_client: TestClient) -> None:
    r = admin_client.get("/does-not-exist")
    assert r.status_code == 404
    assert r.headers["content-type"].startswith("text/html")
