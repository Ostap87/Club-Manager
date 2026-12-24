# ruff: noqa: F811 - the fixtures of test_sign_in_protection are imported and named as arguments
"""Nobody is kept out of their own account, and nothing old comes back: the lock of a
sign-in is counted for a known browser by itself, a change of the sign-in data ends the
other sessions, a reset by somebody else ends the links «Це не я» sent before, and what
must wait for two-step sign-in waits."""

from __future__ import annotations

import argparse
from typing import Any

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app import cli
from app.core.auth import account_lock, second_step
from app.core.auth.deps import safe_next
from app.core.auth.devices import DEVICE_COOKIE
from app.core.auth.second_step import GRACE_DAYS
from app.core.config import Settings
from app.core.models import LoginAttempt, SignInChange, User
from app.core.web.templating import redirect
from tests.api.test_sign_in_protection import (  # noqa: F401
    _alarm,
    _change_email,
    _coach,
    _code,
    _outbox,
    _password_step,
    _set_up,
    _upgraded,
    mailbox,
    settings,
    stranger,
)
from tests.conftest import (
    ADMIN_PASSWORD,
    COACH_PASSWORD,
    Seed,
    grant_powers,
    page_csrf,
    web_login,
)

WRONG = "Wrong-Horse-77"
ELSEWHERE = ("203.0.113.9", 50000)


def _try(app: FastAPI, password: str, cookies: dict[str, str] | None = None, **kw: Any) -> Any:
    with TestClient(app, cookies=cookies or {}, **kw) as c:
        return c.post("/api/v1/auth/login", json={"username": "coach", "password": password})


def _known(c: TestClient) -> dict[str, str]:
    return {DEVICE_COOKIE: c.cookies[DEVICE_COOKIE]}


# ---- the lock ----------------------------------------------------------------------------------


def test_a_known_browser_is_not_locked_by_tries_made_elsewhere(
    app: FastAPI, coach_client: TestClient, settings: Settings
) -> None:
    for _ in range(settings.login_max_attempts):
        assert _try(app, WRONG).json()["code"] == "auth.login.invalid"
    # Without the cookie the login is locked as before, and the answer says for how long.
    locked = _try(app, COACH_PASSWORD)
    assert (locked.status_code, locked.json()["code"]) == (400, "auth.login.locked")
    minutes = locked.json()["minutes"]
    assert 1 <= minutes <= settings.login_lockout_minutes
    assert f"{minutes} хв" in locked.json()["detail"]
    with TestClient(app) as c:
        data = {"username": "coach", "password": WRONG, "csrf_token": page_csrf(c), "next": "/"}
        assert f"{minutes} хв" in c.post("/login", data=data).text
    # The person's own browser signs in.
    assert _try(app, COACH_PASSWORD, _known(coach_client)).status_code == 200


def test_without_the_cookie_nobody_gets_more_tries_than_before(
    app: FastAPI, coach_client: TestClient, settings: Settings
) -> None:
    """Neither a sign-in of the person from a known browser nor one from a new browser at
    another address gives the guesser a try."""
    limit = settings.login_max_attempts
    for _ in range(limit - 1):
        assert _try(app, WRONG, client=ELSEWHERE).json()["code"] == "auth.login.invalid"
    assert _try(app, COACH_PASSWORD, _known(coach_client)).status_code == 200
    assert _try(app, COACH_PASSWORD).status_code == 200  # a new browser, another address
    assert _try(app, WRONG, client=ELSEWHERE).json()["code"] == "auth.login.invalid"
    for password in (WRONG, COACH_PASSWORD):
        assert _try(app, password, client=ELSEWHERE).json()["code"] == "auth.login.locked"


def test_a_copied_cookie_gives_its_own_tries_and_no_more(
    app: FastAPI, coach_client: TestClient, db: Session, settings: Settings
) -> None:
    copied = _known(coach_client)
    limit = settings.login_max_attempts
    answers = [_try(app, WRONG, copied, client=ELSEWHERE).json()["code"] for _ in range(limit + 2)]
    assert answers == ["auth.login.invalid"] * limit + ["auth.login.locked"] * 2
    assert _try(app, COACH_PASSWORD, copied).json()["code"] == "auth.login.locked"
    # A sign-in without the cookie does not open that count again.
    assert _try(app, COACH_PASSWORD).status_code == 200
    assert _try(app, COACH_PASSWORD, copied).json()["code"] == "auth.login.locked"
    # The tries are written with the device, not with the login name's count.
    counted = select(func.count()).where(LoginAttempt.device_id.is_not(None))
    assert db.scalar(counted) == limit


def test_the_cookie_of_a_new_device_nobody_vouched_for_has_no_count_of_its_own(
    app: FastAPI, coach_client: TestClient, stranger: TestClient, settings: Settings
) -> None:
    for _ in range(settings.login_max_attempts):
        _try(app, WRONG)
    assert _try(app, COACH_PASSWORD, _known(stranger)).json()["code"] == "auth.login.locked"
    # Nor has the cookie of another account's device.
    assert _try(app, COACH_PASSWORD, {DEVICE_COOKIE: "A" * 43}).status_code == 400


def test_a_right_sign_in_clears_the_wrong_tries_before_it(
    app: FastAPI, coach_client: TestClient, settings: Settings
) -> None:
    for cookies in (None, _known(coach_client)):
        for _ in range(settings.login_max_attempts - 1):
            assert _try(app, WRONG, cookies).status_code == 400
        assert _try(app, COACH_PASSWORD, cookies).status_code == 200
        assert _try(app, WRONG, cookies).json()["code"] == "auth.login.invalid"  # one slip
        assert _try(app, COACH_PASSWORD, cookies).status_code == 200


def test_a_right_password_gives_no_new_tries_for_the_code(
    app: FastAPI, coach_client: TestClient, db: Session, seed: Seed, settings: Settings
) -> None:
    secret, _codes = _set_up(coach_client)
    body = {"username": "coach", "password": COACH_PASSWORD}
    for _ in range(settings.login_max_attempts):
        with TestClient(app) as c:
            assert c.post("/api/v1/auth/login", json=body).json()["two_factor_required"]
            r = c.post("/api/v1/auth/2fa/verify", json={"code": "000000"})
            assert r.json()["code"] == "auth.2fa.code_invalid"
    with TestClient(app) as c:
        assert c.post("/api/v1/auth/login", json=body).json()["code"] == "auth.login.locked"
    # The known browser goes through both steps, by its own count.
    coach = _coach(db, seed)
    coach.totp_last_step = None
    db.commit()
    with TestClient(app, cookies=_known(coach_client)) as own:
        assert own.post("/api/v1/auth/login", json=body).json()["two_factor_required"]
        r = own.post("/api/v1/auth/2fa/verify", json={"code": "000000"})
        assert r.json()["code"] == "auth.2fa.code_invalid"
        assert own.post("/api/v1/auth/2fa/verify", json={"code": _code(secret)}).status_code == 204
        assert own.get("/api/v1/auth/me").status_code == 200


# ---- a change of the sign-in data ends the other sessions --------------------------------------


def test_switching_two_step_sign_in_on_ends_the_other_sessions(
    app: FastAPI, coach_client: TestClient, stranger: TestClient
) -> None:
    r = coach_client.post("/api/v1/auth/2fa/setup", json={})
    r = coach_client.post("/api/v1/auth/2fa/confirm", json={"code": _code(r.json()["secret"])})
    assert r.status_code == 200 and r.json()["sessions_ended"] == 1
    assert stranger.get("/api/v1/auth/me").status_code == 401
    assert coach_client.get("/api/v1/auth/me").status_code == 200


def test_the_page_says_that_the_other_sessions_ended(
    app: FastAPI, admin_client: TestClient, coach_client: TestClient, stranger: TestClient
) -> None:
    import re

    page = coach_client.post("/account/2fa/setup").text
    secret = re.search(r'data-copy="([A-Z2-7]{16,})"', page)
    assert secret
    r = coach_client.post("/account/2fa/confirm", data={"code": _code(secret.group(1))})
    assert "data-recovery-codes" in r.text and "data-sessions-ended" in r.text
    # Nothing is said when there was no other session.
    r = admin_client.post("/api/v1/auth/2fa/setup", json={})
    r = admin_client.post("/api/v1/auth/2fa/confirm", json={"code": _code(r.json()["secret"])})
    assert r.json()["sessions_ended"] == 0


def test_a_change_of_the_address_ends_the_other_sessions(
    app: FastAPI, coach_client: TestClient, stranger: TestClient, mailbox: list[Any]
) -> None:
    body = {"email": "new@example.com", "current_password": COACH_PASSWORD}
    r = coach_client.put("/api/v1/auth/email", json=body)
    assert r.status_code == 200 and r.json()["sessions_ended"] == 1
    assert stranger.get("/api/v1/auth/me").status_code == 401
    # The page says so, and only when a session ended.
    with TestClient(app) as third:
        web_login(third, "coach", COACH_PASSWORD)
        data = {"email": "next@example.com", "current_password": COACH_PASSWORD}
        assert (
            "Сеанси на інших пристроях завершено"
            in coach_client.post("/account/email", data=data).text
        )
        assert third.get("/api/v1/auth/me").status_code == 401
    data = {"email": "last@example.com", "current_password": COACH_PASSWORD}
    page = coach_client.post("/account/email", data=data).text
    assert "Пошту збережено" in page and "Сеанси на інших пристроях завершено" not in page


def test_a_change_from_a_new_device_leaves_the_sessions_that_can_answer(
    app: FastAPI, coach_client: TestClient, stranger: TestClient, mailbox: list[Any]
) -> None:
    """Whoever signed in with a stolen password must not sign the owner out and switch a
    second step of their own on: the known browser still answers «Це не я»."""
    with TestClient(app) as third:
        web_login(third, "coach", COACH_PASSWORD)
        _change_email(stranger, "other@example.net")
        assert third.get("/api/v1/auth/me").status_code == 401  # another new device
        assert coach_client.get("/api/v1/auth/me").status_code == 200
    _set_up(stranger)
    assert coach_client.get("/api/v1/auth/me").status_code == 200
    assert len(coach_client.get("/api/v1/auth/devices/new").json()) == 2


# ---- what waits for two-step sign-in ----------------------------------------------------------


def test_an_administrator_whose_days_are_over_does_nothing_for_others(
    admin_client: TestClient, db: Session, seed: Seed
) -> None:
    _upgraded(db, GRACE_DAYS + 1)
    refused = (403, "two_factor_setup_required")
    r = admin_client.get("/api/v1/auth/2fa/users")
    assert (r.status_code, r.json()["detail"]) == refused
    r = admin_client.post(f"/api/v1/auth/2fa/users/{seed.coach.id}/reset")
    assert (r.status_code, r.json()["detail"]) == refused
    r = admin_client.get("/admin/2fa", follow_redirects=False)
    assert r.status_code == 303 and r.headers["location"] == "/account/2fa"
    for path in (f"/admin/2fa/{seed.coach.id}/reset", "/account/2fa/later"):
        r = admin_client.post(path, follow_redirects=False)
        assert r.status_code == 303 and r.headers["location"] == "/account/2fa"
    # Their own setup goes on.
    assert admin_client.get("/api/v1/auth/2fa").status_code == 200
    assert "data-qr" in admin_client.post("/account/2fa/setup").text
    _set_up(admin_client)
    assert admin_client.get("/api/v1/auth/2fa/users").status_code == 200


@pytest.mark.parametrize(
    ("path", "allowed"),
    [
        ("/account/2fa", True),
        ("/account/2fa/setup", True),
        ("/account/2fa/confirm", True),
        ("/api/v1/auth/2fa", True),
        ("/api/v1/auth/2fa/setup", True),
        ("/api/v1/auth/2fa/confirm", True),
        ("/api/v1/auth/password", True),
        ("/api/v1/auth/me", True),
        ("/logout", True),
        ("/api/v1/auth/2fa/users", False),
        ("/api/v1/auth/2fa/users/01ABC/reset", False),
        ("/api/v1/auth/2fa/disable", False),
        ("/account/2fa/anything", False),
        ("/account/password/x", False),
        ("/api/v1/auth/me/x", False),
        ("/account/2fa/", False),
    ],
)
def test_only_the_exact_paths_of_the_own_setup_open(path: str, allowed: bool) -> None:
    assert second_step.path_allowed(path) is allowed


# ---- where a sign-in leads -----------------------------------------------------------------------


@pytest.mark.parametrize(
    "value",
    [
        "/\t/evil.example",
        "/\r\nSet-Cookie: a=b",
        "/a\nb",
        "/\x00",
        "/a\x1fb",
        "/a\x7fb",
        "/\\evil.example",
        "//evil.example",
        "https://evil.example",
        "",
        None,
    ],
)
def test_an_address_with_control_characters_is_not_a_way_back(value: str | None) -> None:
    assert safe_next(value) == "/"


def test_a_plain_local_address_is_a_way_back() -> None:
    assert safe_next("/athletes?group=1&q=%D0%B0#top") == "/athletes?group=1&q=%D0%B0#top"


def test_the_redirect_of_a_partial_request_is_encoded() -> None:
    response = redirect("/athletes?q=а б&x=%D0%B0", htmx=True)
    assert response.headers["HX-Redirect"] == "/athletes?q=%D0%B0%20%D0%B1&x=%D0%B0"
    assert redirect("/a\r\nX-Other: 1", htmx=True).headers["HX-Redirect"] == "/a%0D%0AX-Other:%201"


def test_a_sign_in_never_leads_to_an_address_with_a_tab(app: FastAPI, seed: Seed) -> None:
    with TestClient(app) as c:
        data = {
            "username": "coach",
            "password": COACH_PASSWORD,
            "csrf_token": page_csrf(c),
            "next": "/\t/evil.example",
        }
        r = c.post("/login", data=data, headers={"HX-Request": "true"})
        assert r.headers["HX-Redirect"] == "/"


# ---- a reset by somebody else --------------------------------------------------------------------


def _admin_password(app: FastAPI, db: Session, seed: Seed, _settings: Settings) -> None:
    with TestClient(app) as c:
        web_login(c, "admin", ADMIN_PASSWORD)
        body = {"password": "Lelek-Chaika-Vyshnia-41"}
        r = c.post(f"/api/v1/admin/users/{seed.coach.id}/password", json=body)
        assert r.status_code == 204, r.text


def _cli_password(app: FastAPI, db: Session, seed: Seed, settings: Settings) -> None:
    cli.cmd_reset_password(settings, argparse.Namespace(username="coach"))


def _admin_second_step(app: FastAPI, db: Session, seed: Seed, _settings: Settings) -> None:
    with TestClient(app) as c:
        web_login(c, "admin", ADMIN_PASSWORD)
        r = c.post(f"/api/v1/auth/2fa/users/{seed.coach.id}/reset")
        assert r.status_code == 204, r.text


def _cli_second_step(app: FastAPI, db: Session, seed: Seed, settings: Settings) -> None:
    cli.cmd_reset_2fa(settings, argparse.Namespace(username="coach"))


@pytest.mark.parametrize(
    "reset", [_admin_password, _cli_password, _admin_second_step, _cli_second_step]
)
def test_after_a_reset_by_somebody_else_an_old_letter_does_nothing(
    app: FastAPI,
    coach_client: TestClient,
    stranger: TestClient,
    mailbox: list[Any],
    db: Session,
    seed: Seed,
    settings: Settings,
    reset: Any,
) -> None:
    path = _alarm(mailbox)
    _change_email(stranger, "other@example.net")
    db.rollback()
    reset(app, db, seed, settings)
    coach = _coach(db, seed)
    stored = coach.password_hash
    with TestClient(app) as guest:
        assert guest.get(path).status_code == 404
        assert guest.post(path, data={"csrf_token": page_csrf(guest)}).status_code == 404
    coach = _coach(db, seed)
    # The password just given still works; the address went back with the reset itself.
    assert coach.password_hash == stored and coach.email == "coach@example.com"
    assert db.scalar(select(func.count()).select_from(SignInChange)) == 0


def test_the_command_for_a_temporary_password_holds_the_account(
    app: FastAPI, db: Session, seed: Seed, settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    held: list[str] = []
    real = account_lock.hold_account

    def hold(session: Session, user: User) -> None:
        held.append(user.username)
        real(session, user)

    monkeypatch.setattr(account_lock, "hold_account", hold)
    cli.cmd_reset_password(settings, argparse.Namespace(username="coach"))
    assert held == ["coach"]


# ---- the address of a protected account ---------------------------------------------------------


def test_a_coach_with_the_administrators_powers_cannot_remove_their_address(
    app: FastAPI,
    admin_client: TestClient,
    coach_client: TestClient,
    db: Session,
    seed: Seed,
) -> None:
    seed.coach.email = "coach@example.com"
    db.commit()
    assert grant_powers(admin_client, db, seed.coach.id).status_code == 204
    with TestClient(app) as c:
        web_login(c, "coach", COACH_PASSWORD)
        body = {"email": "", "current_password": COACH_PASSWORD}
        r = c.put("/api/v1/auth/email", json=body)
        assert r.status_code == 400 and r.json()["errors"] == {"email": "auth.email.required_admin"}
        # Nor on the page of the people, where their own account is.
        body = {"display_name": "Coach", "is_active": True, "email": None}
        r = c.patch(f"/api/v1/admin/users/{seed.coach.id}", json=body)
        assert r.status_code == 422, r.text
        assert r.json()["detail"]["errors"] == {"email": "admin.users.error.email_required"}
    # Nor does the super-administrator leave such an account without one.
    r = admin_client.patch(f"/api/v1/admin/users/{seed.coach.id}", json=body)
    assert r.status_code == 422, r.text
    assert r.json()["detail"]["errors"] == {"email": "admin.users.error.email_required"}
    assert _coach(db, seed).email == "coach@example.com"
