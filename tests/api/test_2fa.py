"""Two-factor authentication: setup, login step, replay, recovery codes, lockout, reset."""

from __future__ import annotations

import shutil
from collections.abc import Iterator
from datetime import timedelta
from pathlib import Path
from urllib.parse import unquote

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.auth import totp
from app.core.auth.service import hash_token
from app.core.auth.twofactor import TwoFactorService
from app.core.db import get_db, utcnow
from app.core.models import AuditLog, RecoveryCode, Role, User, UserSession
from tests.conftest import (
    ADMIN_PASSWORD,
    COACH_PASSWORD,
    Seed,
    add_user,
    make_settings,
    page_csrf,
    web_login,
)


def _enable(client: TestClient) -> tuple[str, list[str]]:
    """Enable 2FA for the logged-in user through the API; return (secret, recovery codes)."""
    r = client.post("/api/v1/auth/2fa/setup")
    assert r.status_code == 200, r.text
    secret = r.json()["secret"]
    assert r.json()["qr_svg"].startswith("<svg")
    code = totp.code_at(secret, totp.current_step())
    r = client.post("/api/v1/auth/2fa/confirm", json={"code": code})
    assert r.status_code == 200, r.text
    return secret, r.json()["recovery_codes"]


def _password_step(client: TestClient, username: str, password: str) -> str:
    token = page_csrf(client)
    r = client.post(
        "/login",
        data={"username": username, "password": password, "csrf_token": token, "next": "/athletes"},
        follow_redirects=False,
    )
    assert r.status_code == 303, r.text
    return unquote(r.headers["location"])


def _code_step(client: TestClient, code: str) -> int:
    token = page_csrf(client, "/login/2fa")
    r = client.post(
        "/login/2fa",
        data={"code": code, "csrf_token": token, "next": "/athletes"},
        follow_redirects=False,
    )
    return r.status_code


def _next_code(secret: str, offset: int = 1) -> str:
    """A code for a later step than the one just used (each step works once)."""
    return totp.code_at(secret, totp.current_step() + offset)


def test_setup_confirm_and_status(admin_client: TestClient, db: Session) -> None:
    status = admin_client.get("/api/v1/auth/2fa").json()
    assert status.pop("due_at")  # obligatory for an administrator, with days to set it up
    assert status == {"enabled": False, "recovery_codes_left": 0, "required": True}
    page = admin_client.get("/account/2fa")
    assert page.status_code == 200
    secret, codes = _enable(admin_client)
    assert len(codes) == 10
    status = admin_client.get("/api/v1/auth/2fa").json()
    assert status["enabled"] is True and status["recovery_codes_left"] == 10
    assert "data-recovery-codes" not in admin_client.get("/account/2fa").text  # shown once

    user = db.scalar(select(User).where(User.username == "admin"))
    assert user is not None
    db.refresh(user)
    assert user.totp_secret and secret not in user.totp_secret  # encrypted at rest
    for row in db.scalars(select(RecoveryCode).where(RecoveryCode.user_id == user.id)):
        assert all(c.replace("-", "") not in row.code_hash for c in codes)
    audit = db.scalars(select(AuditLog)).all()
    assert any(a.action == "2fa_enabled" for a in audit)
    dump = " ".join(f"{a.summary} {a.changes}" for a in audit)
    assert secret not in dump
    assert all(c not in dump for c in codes)


def test_web_setup_flow_renders_qr_and_codes(admin_client: TestClient, db: Session) -> None:
    r = admin_client.post("/account/2fa/setup")
    assert r.status_code == 200
    assert "data-qr" in r.text and "<svg" in r.text
    user = db.scalar(select(User).where(User.username == "admin"))
    assert user is not None and user.totp_secret
    db.refresh(user)
    secret = totp.decrypt_secret(
        user.totp_secret, "test-secret-key-not-for-production-use-0123456789"
    )
    # The key for typing by hand is copied without the spaces that group it.
    assert f'data-copy="{secret}"' in r.text and 'class="copy-value' in r.text
    r = admin_client.post("/account/2fa/confirm", data={"code": "000000"})
    assert r.status_code == 400
    assert "data-qr" in r.text  # same setup shown again
    r = admin_client.post(
        "/account/2fa/confirm", data={"code": totp.code_at(secret, totp.current_step())}
    )
    assert r.status_code == 200
    assert r.text.count('<li class="copy-value">') >= 10 and "data-recovery-codes" in r.text
    assert "data-copy-codes" in r.text  # all the codes at once


def test_wrong_code_does_not_enable(admin_client: TestClient) -> None:
    admin_client.post("/api/v1/auth/2fa/setup")
    r = admin_client.post("/api/v1/auth/2fa/confirm", json={"code": "123456"})
    assert r.status_code == 400
    assert r.json()["code"] == "auth.2fa.code_invalid"
    assert admin_client.get("/api/v1/auth/2fa").json()["enabled"] is False


def test_login_requires_code_and_rotates_session(
    app: FastAPI, admin_client: TestClient, db: Session
) -> None:
    secret, _ = _enable(admin_client)
    with TestClient(app) as c:
        target = _password_step(c, "admin", ADMIN_PASSWORD)
        assert target == "/login/2fa?next=/athletes"
        pending_token = c.cookies.get("scm_session")
        assert pending_token
        pending = db.get(UserSession, hash_token(pending_token))
        assert pending is not None and pending.pending_2fa
        # A pending session reaches nothing: pages, API, the login page sends it on.
        assert c.get("/api/v1/auth/me").status_code == 401
        assert c.get("/api/v1/athletes").status_code == 401
        assert c.get("/athletes", follow_redirects=False).headers["location"].startswith("/login")
        assert c.get("/login", follow_redirects=False).headers["location"].startswith("/login/2fa")
        assert c.get("/account/2fa", follow_redirects=False).status_code == 303

        assert _code_step(c, "000000") == 400
        assert _code_step(c, _next_code(secret)) == 303
        new_token = c.cookies.get("scm_session")
        assert new_token and new_token != pending_token
        assert c.get("/api/v1/auth/me").status_code == 200
    db.expire_all()
    assert db.get(UserSession, hash_token(pending_token)) is None


def test_same_time_step_cannot_be_reused(app: FastAPI, admin_client: TestClient) -> None:
    secret, _ = _enable(admin_client)
    code = _next_code(secret)
    with TestClient(app) as c:
        _password_step(c, "admin", ADMIN_PASSWORD)
        assert _code_step(c, code) == 303
    with TestClient(app) as c:
        _password_step(c, "admin", ADMIN_PASSWORD)
        assert _code_step(c, code) == 400  # replay of the same step


def test_recovery_code_works_once(app: FastAPI, admin_client: TestClient, db: Session) -> None:
    _, codes = _enable(admin_client)
    with TestClient(app) as c:
        _password_step(c, "admin", ADMIN_PASSWORD)
        assert _code_step(c, codes[0].upper()) == 303
    with TestClient(app) as c:
        _password_step(c, "admin", ADMIN_PASSWORD)
        assert _code_step(c, codes[0]) == 400
        assert _code_step(c, codes[1]) == 303
        assert c.get("/api/v1/auth/2fa").json()["recovery_codes_left"] == 8
    assert db.scalars(select(AuditLog).where(AuditLog.action == "2fa_recovery_used")).all()


def test_code_step_lockout(app: FastAPI, admin_client: TestClient) -> None:
    secret, _ = _enable(admin_client)
    with TestClient(app) as c:
        _password_step(c, "admin", ADMIN_PASSWORD)
        for _ in range(5):
            assert _code_step(c, "000000") == 400
        token = page_csrf(c, "/login/2fa")
        r = c.post("/login/2fa", data={"code": _next_code(secret), "csrf_token": token})
        assert r.status_code == 400
        assert "Забагато" in r.text  # locked even with a correct code


def test_pending_session_expires(app: FastAPI, admin_client: TestClient, db: Session) -> None:
    secret, _ = _enable(admin_client)
    with TestClient(app) as c:
        _password_step(c, "admin", ADMIN_PASSWORD)
        token = c.cookies.get("scm_session")
        assert token
        sess = db.get(UserSession, hash_token(token))
        assert sess is not None
        assert sess.expires_at.replace(tzinfo=None) <= (utcnow() + timedelta(minutes=5)).replace(
            tzinfo=None
        )
        sess.expires_at = utcnow() - timedelta(seconds=1)
        db.commit()
        assert c.get("/login/2fa", follow_redirects=False).headers["location"] == "/login"
        assert (
            _code_step(c, _next_code(secret)) != 303 or c.get("/api/v1/auth/me").status_code == 401
        )


def test_api_login_with_second_step(app: FastAPI, admin_client: TestClient) -> None:
    secret, _ = _enable(admin_client)
    with TestClient(app) as c:
        r = c.post("/api/v1/auth/login", json={"username": "admin", "password": ADMIN_PASSWORD})
        assert r.json()["two_factor_required"] is True
        assert c.get("/api/v1/auth/me").status_code == 401
        assert c.post("/api/v1/auth/2fa/verify", json={"code": "000000"}).status_code == 400
        assert (
            c.post("/api/v1/auth/2fa/verify", json={"code": _next_code(secret)}).status_code == 204
        )
        assert c.get("/api/v1/auth/me").status_code == 200


def test_cancel_second_step(app: FastAPI, admin_client: TestClient) -> None:
    _enable(admin_client)
    with TestClient(app) as c:
        _password_step(c, "admin", ADMIN_PASSWORD)
        token = page_csrf(c, "/login/2fa")
        r = c.post("/login/2fa/cancel", data={"csrf_token": token}, follow_redirects=False)
        assert r.headers["location"] == "/login"
        assert c.get("/login").status_code == 200


def test_disable_requires_password_and_code(coach_client: TestClient) -> None:
    """A coach may switch it off; for an administrator it is obligatory (below)."""
    secret, codes = _enable(coach_client)
    bad_pw = {"password": "wrong-password", "code": _next_code(secret)}
    assert coach_client.post("/api/v1/auth/2fa/disable", json=bad_pw).status_code == 400
    bad_code = {"password": COACH_PASSWORD, "code": "000000"}
    assert coach_client.post("/api/v1/auth/2fa/disable", json=bad_code).status_code == 400
    ok = {"password": COACH_PASSWORD, "code": codes[3]}
    assert coach_client.post("/api/v1/auth/2fa/disable", json=ok).status_code == 204
    assert coach_client.get("/api/v1/auth/2fa").json()["enabled"] is False


def test_regenerate_requires_current_code(admin_client: TestClient) -> None:
    secret, codes = _enable(admin_client)
    r = admin_client.post("/api/v1/auth/2fa/recovery-codes", json={"code": codes[0]})
    assert r.status_code == 400  # a recovery code is not enough here
    r = admin_client.post("/api/v1/auth/2fa/recovery-codes", json={"code": _next_code(secret)})
    assert r.status_code == 200
    assert set(r.json()["recovery_codes"]).isdisjoint(codes)


def test_reset_rules(app: FastAPI, seed: Seed, db: Session) -> None:
    add_user(db, seed.club, "clubadmin", ADMIN_PASSWORD, Role.ADMIN)
    with TestClient(app) as c:  # coach: not an admin at all
        web_login(c, "coach", COACH_PASSWORD)
        assert c.post(f"/api/v1/auth/2fa/users/{seed.admin.id}/reset").status_code == 403
        assert c.get("/admin/2fa").status_code == 403
    with TestClient(app) as c:  # club admin: non-admin users of the club only
        web_login(c, "clubadmin", ADMIN_PASSWORD)
        for u in (seed.admin, seed.coach):
            db.refresh(u)
            u.totp_enabled = True
        db.commit()
        # The super-administrator is not found by anyone else.
        assert c.post(f"/api/v1/auth/2fa/users/{seed.admin.id}/reset").status_code == 404
        assert c.post(f"/api/v1/auth/2fa/users/{seed.coach.id}/reset").status_code == 204
        listing = {u["username"]: u for u in c.get("/api/v1/auth/2fa/users").json()}
        assert listing["coach"]["enabled"] is False
        assert "admin" not in listing  # the super-administrator is not listed
        page = c.get("/admin/2fa")
        assert page.status_code == 200
        assert 'data-copy="coach"' in page.text
    db.expire_all()
    assert db.scalars(select(AuditLog).where(AuditLog.action == "2fa_reset")).all()


def test_superadmin_can_reset_admin_and_cli(seed: Seed, db: Session, settings: object) -> None:
    from app.core.context import Actor

    club_admin = add_user(db, seed.club, "clubadmin", ADMIN_PASSWORD, Role.ADMIN)
    club_admin.totp_enabled = True
    seed.admin.totp_enabled = True
    db.commit()
    svc = TwoFactorService(db, settings)  # type: ignore[arg-type]
    superadmin = Actor(seed.admin.id, "Admin", seed.club.id, Role.ADMIN, is_superadmin=True)
    svc.reset(superadmin, club_admin)
    assert club_admin.totp_enabled is False
    svc.reset_by_cli(seed.admin)
    assert seed.admin.totp_enabled is False


def test_cli_has_reset_command() -> None:
    from app import cli

    with pytest.raises(SystemExit):
        cli.main(["reset-2fa", "--help"])


# ---- SCM_REQUIRE_2FA_FOR_ADMINS ------------------------------------------------------------


@pytest.fixture
def strict_app(tmp_path: Path, template_db: Path) -> Iterator[FastAPI]:
    from app.main import create_app

    data_dir = tmp_path / "strict"
    data_dir.mkdir()
    shutil.copy(template_db, data_dir / "scm.db")
    application = create_app(make_settings(data_dir, require_2fa_for_admins=True))
    yield application
    get_db().engine.dispose()


def test_admin_must_set_up_2fa_when_required(strict_app: FastAPI) -> None:
    session = get_db().session()
    from app.core.models import Club

    club = Club(name="Strict Club", slug="strict")
    session.add(club)
    session.flush()
    add_user(session, club, "boss", ADMIN_PASSWORD, Role.ADMIN)
    add_user(session, club, "trainer", COACH_PASSWORD, Role.COACH)
    session.close()
    with TestClient(strict_app) as c:
        assert _password_step(c, "boss", ADMIN_PASSWORD) == "/account/2fa"
        assert c.get("/api/v1/auth/me").status_code == 401
        assert c.get("/", follow_redirects=False).headers["location"].startswith("/login")
        assert c.get("/login", follow_redirects=False).headers["location"] == "/account/2fa"
        page = c.get("/account/2fa")
        assert page.status_code == 200 and "data-qr" in page.text
        r = c.post("/api/v1/auth/2fa/setup", json={})
        secret = r.json()["secret"]
        code = totp.code_at(secret, totp.current_step())
        r = c.post("/api/v1/auth/2fa/confirm", json={"code": code})
        assert r.status_code == 200
        me = c.get("/api/v1/auth/me")
        assert me.status_code == 200  # full session now
        c.headers["X-CSRF-Token"] = me.json()["csrf_token"]
        status = c.get("/api/v1/auth/2fa").json()
        assert status["required"] is True
        body = {"password": ADMIN_PASSWORD, "code": _next_code(secret)}
        r = c.post("/api/v1/auth/2fa/disable", json=body)
        assert r.json()["code"] == "auth.2fa.required_cannot_disable"
    with TestClient(strict_app) as c:  # coaches are not forced
        assert _password_step(c, "trainer", COACH_PASSWORD) == "/athletes"


def test_digit_only_recovery_code_and_changed_secret_key(
    app: FastAPI, seed: Seed, db: Session
) -> None:
    """A recovery code made only of digits is still a recovery code; after the app secret
    changed (restore without .secret_key) the TOTP secret is unreadable, a code fails
    cleanly and recovery codes still sign the user in."""
    with TestClient(app) as c:
        web_login(c, "coach", COACH_PASSWORD)
        secret, _codes = _enable(c)
    user = db.scalars(select(User).where(User.username == "coach")).one()
    db.add(RecoveryCode(user_id=user.id, code_hash=totp.hash_recovery_code("23456-78923")))
    user.totp_secret = totp.encrypt_secret(secret, "another-secret-key-" + "x" * 40)
    db.commit()
    with TestClient(app) as c:
        _password_step(c, "coach", COACH_PASSWORD)
        assert _code_step(c, _next_code(secret)) == 400
        assert _code_step(c, "2345678923") == 303
        assert c.get("/api/v1/auth/me").status_code == 200
