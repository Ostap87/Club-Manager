# ruff: noqa: F811 - the fixtures of test_sign_in_protection are imported and named as arguments
"""What a reset by somebody else puts back, what an administrator's change of an address
ends, and how a person gets into a new browser when the day took its number of them."""

from __future__ import annotations

import argparse
import logging
import re
from datetime import timedelta
from typing import Any

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import func, select, text
from sqlalchemy.orm import Session

from app import cli
from app.core.auth.devices import DEVICE_COOKIE
from app.core.config import Settings
from app.core.db import utcnow
from app.core.models import KnownDevice, PasswordReset, UserSession
from tests.api.test_sign_in_protection import (  # noqa: F401
    NEW_CHAT,
    OLD_CHAT,
    PUBLIC,
    _alarm,
    _answer,
    _change_email,
    _chat,
    _coach,
    _code,
    _devices,
    _link,
    _outbox,
    _set_up,
    _stale,
    _text,
    bot,
    mailbox,
    settings,
    stranger,
)
from tests.conftest import (
    COACH_PASSWORD,
    Seed,
    page_csrf,
)

OWN = "coach@example.com"
THEIRS = "other@example.net"
LINK_RE = re.compile(re.escape(PUBLIC) + r"(/login/new-device/[A-Za-z0-9_-]+)")
BODY = {"username": "coach", "password": COACH_PASSWORD}


# ---- A. a reset by somebody else puts back what a new device set --------------------------------


def _admin_password(c: TestClient, seed: Seed, settings: Settings, capsys: Any) -> str:
    r = c.post(
        f"/admin/users/{seed.coach.id}/password", data={"password": "Lelek-Chaika-Vyshnia-41"}
    )
    assert r.status_code == 200, r.text
    return str(r.text)


def _cli_password(c: TestClient, seed: Seed, settings: Settings, capsys: Any) -> str:
    capsys.readouterr()
    cli.cmd_reset_password(settings, argparse.Namespace(username="coach"))
    return str(capsys.readouterr().out)


def _admin_second_step(c: TestClient, seed: Seed, settings: Settings, capsys: Any) -> str:
    r = c.post(f"/admin/2fa/{seed.coach.id}/reset")
    assert r.status_code == 200, r.text
    return str(r.text)


def _cli_second_step(c: TestClient, seed: Seed, settings: Settings, capsys: Any) -> str:
    capsys.readouterr()
    cli.cmd_reset_2fa(settings, argparse.Namespace(username="coach"))
    return str(capsys.readouterr().out)


RESETS = pytest.mark.parametrize(
    "reset", [_admin_password, _cli_password, _admin_second_step, _cli_second_step]
)


@RESETS
def test_a_reset_puts_back_the_address_a_new_device_set_and_says_so(
    admin_client: TestClient,
    coach_client: TestClient,
    stranger: TestClient,
    mailbox: list[Any],
    db: Session,
    seed: Seed,
    settings: Settings,
    capsys: Any,
    reset: Any,
) -> None:
    _change_email(stranger, THEIRS)
    mailbox.clear()
    said = reset(admin_client, seed, settings, capsys)
    assert _coach(db, seed).email == OWN
    # Whoever resets is told which address the account has and that it was put back.
    assert OWN in said and THEIRS not in said
    assert ("повернуто" in said) or ("put back" in said)
    # Both addresses are told, as after «Це не я».
    assert {m[0] for m in mailbox} == {OWN, THEIRS}


@RESETS
def test_a_reset_leaves_the_address_the_person_set_from_a_known_device(
    admin_client: TestClient,
    coach_client: TestClient,
    mailbox: list[Any],
    db: Session,
    seed: Seed,
    settings: Settings,
    capsys: Any,
    reset: Any,
) -> None:
    _change_email(coach_client, "mine@example.com")
    mailbox.clear()
    said = reset(admin_client, seed, settings, capsys)
    assert _coach(db, seed).email == "mine@example.com"
    if reset is not _admin_second_step:  # that one goes back to the list of two-step sign-in
        assert "mine@example.com" in said
    assert "повернуто" not in said and "put back" not in said
    assert not mailbox


def test_the_address_the_administrator_sets_in_the_same_action_stays(
    admin_client: TestClient,
    coach_client: TestClient,
    stranger: TestClient,
    mailbox: list[Any],
    db: Session,
    seed: Seed,
) -> None:
    _change_email(stranger, THEIRS)
    if c := admin_client:
        body = {"display_name": "Coach", "is_active": True, "email": "set@example.org"}
        assert c.patch(f"/api/v1/admin/users/{seed.coach.id}", json=body).status_code == 200
        body = {"password": "Lelek-Chaika-Vyshnia-41"}
        assert c.post(f"/api/v1/admin/users/{seed.coach.id}/password", json=body).status_code == 204
    assert _coach(db, seed).email == "set@example.org"


def test_a_reset_links_the_chat_from_before_a_new_device_again(
    admin_client: TestClient,
    bot: None,
    coach_client: TestClient,
    stranger: TestClient,
    db: Session,
    seed: Seed,
) -> None:
    _link(db, coach_client, OLD_CHAT)
    _link(db, stranger, NEW_CHAT)
    assert _chat(db, seed.coach) == NEW_CHAT
    if c := admin_client:
        body = {"password": "Lelek-Chaika-Vyshnia-41"}
        assert c.post(f"/api/v1/admin/users/{seed.coach.id}/password", json=body).status_code == 204
    assert _chat(db, seed.coach) == OLD_CHAT


# ---- B. an administrator changes somebody's address -----------------------------------------


def test_an_address_changed_by_an_administrator_ends_the_sessions_and_the_links(
    app: FastAPI,
    admin_client: TestClient,
    coach_client: TestClient,
    stranger: TestClient,
    mailbox: list[Any],
    db: Session,
    seed: Seed,
) -> None:
    alarm = _alarm(mailbox)
    with TestClient(app) as guest:
        data = {"identifier": "coach", "csrf_token": page_csrf(guest, "/password/forgot")}
        assert guest.post("/password/forgot", data=data).status_code in (200, 303)
    waiting = select(func.count()).where(
        PasswordReset.user_id == seed.coach.id,
        PasswordReset.used_at.is_(None),
        PasswordReset.cancelled_at.is_(None),
    )
    assert db.scalar(waiting) == 1
    if c := admin_client:
        data = {
            "display_name": "Coach",
            "role": "coach",
            "is_active": "true",
            "email": "new@example.org",
            "email_field": "1",
        }
        page = c.post(f"/admin/users/{seed.coach.id}", data=data)
        assert page.status_code == 200, page.text
        assert "усі сеанси цієї людини завершено" in page.text
    db.rollback()
    assert _coach(db, seed).email == "new@example.org"
    assert coach_client.get("/api/v1/auth/me").status_code == 401
    assert stranger.get("/api/v1/auth/me").status_code == 401
    assert db.scalar(waiting) == 0
    with TestClient(app) as guest:
        assert guest.get(alarm).status_code == 404


def test_a_form_that_keeps_the_address_ends_nothing(
    admin_client: TestClient, coach_client: TestClient, db: Session, seed: Seed
) -> None:
    seed.coach.email = OWN
    db.commit()
    if c := admin_client:
        body = {"display_name": "Coach Renamed", "is_active": True, "email": OWN}
        assert c.patch(f"/api/v1/admin/users/{seed.coach.id}", json=body).status_code == 200
        page = c.post(
            f"/admin/users/{seed.coach.id}",
            data={"display_name": "Coach", "role": "coach", "is_active": "true"},
        )
        assert "усі сеанси цієї людини завершено" not in page.text
    assert coach_client.get("/api/v1/auth/me").status_code == 200


# ---- C. the day's number of new devices ---------------------------------------------------------


@pytest.fixture
def few(settings: Settings) -> int:
    """A day takes three new browsers."""
    settings.new_devices_per_day = 3
    return 3


def _fill(app: FastAPI, n: int) -> None:
    for _ in range(n):
        with TestClient(app) as c:
            assert c.post("/api/v1/auth/login", json=BODY).status_code == 200


def _refused(c: TestClient, password: str = COACH_PASSWORD) -> Any:
    data = {"username": "coach", "password": password, "csrf_token": page_csrf(c), "next": "/"}
    return c.post("/login", data=data, follow_redirects=False)


def _ask(c: TestClient) -> Any:
    return c.post("/login/new-device", data={"csrf_token": page_csrf(c)})


def _letter_link(mailbox: list[Any]) -> str:
    found = [m.group(1) for letter in mailbox if (m := LINK_RE.search(_text(letter)))]
    assert found, "no letter with the link"
    return found[-1]


def _open(app: FastAPI, link: str) -> Any:
    """The link is opened anywhere (the phone with the mail) and its button is pressed."""
    with TestClient(app) as phone:
        page = phone.get(link)
        assert page.status_code == 200 and "data-new-device-allow" in page.text
        return phone.post(link, data={"csrf_token": page_csrf(phone, link)})


def test_a_sign_in_with_the_second_step_is_never_refused_and_not_counted(
    app: FastAPI, coach_client: TestClient, db: Session, seed: Seed, few: int
) -> None:
    secret, _codes = _set_up(coach_client)
    for _ in range(few + 2):
        coach = _coach(db, seed)
        coach.totp_last_step = None
        db.commit()
        with TestClient(app) as c:
            assert c.post("/api/v1/auth/login", json=BODY).json()["two_factor_required"]
            r = c.post("/api/v1/auth/2fa/verify", json={"code": _code(secret)})
            assert r.status_code == 204, r.text
    db.rollback()
    counted = text("SELECT count(*) FROM known_device WHERE counted AND noticed_at IS NOT NULL")
    assert db.execute(counted).scalar() == 0


def test_the_refusal_offers_a_link_that_lets_that_browser_in_once(
    app: FastAPI,
    coach_client: TestClient,
    mailbox: list[Any],
    db: Session,
    seed: Seed,
    few: int,
) -> None:
    _fill(app, few)
    mailbox.clear()
    with TestClient(app) as new, TestClient(app) as other:
        page = _refused(new)
        assert page.status_code == 400 and "data-new-device-link" in page.text
        # Nothing is offered for a wrong password.
        assert "data-new-device-link" not in _refused(other, "Wrong-Horse-77").text
        assert _ask(other).status_code == 404
        sent = _ask(new)
        assert sent.status_code == 200 and "data-new-device-sent" in sent.text
        link = _letter_link(mailbox)
        assert {m[0] for m in mailbox if LINK_RE.search(_text(m))} == {OWN}
        # Only its hash is kept.
        token = link.rsplit("/", 1)[1]
        db.rollback()
        assert token not in str(db.execute(text("SELECT * FROM device_pass")).all())
        # The link alone lets nobody in: it says yes to the browser that asked.
        assert _refused(new).status_code == 400
        done = _open(app, link)
        assert done.status_code == 200 and "data-new-device-allowed" in done.text
        assert _refused(other).status_code == 400  # another browser stays out
        assert _refused(new).status_code == 303
        assert new.get("/api/v1/auth/me").status_code == 200
        # Once: neither the link nor the leave works again.
        with TestClient(app) as guest:
            assert guest.get(link).status_code == 404
        cookies = {k: v for k, v in new.cookies.items() if k != DEVICE_COOKIE}
    with TestClient(app, cookies=cookies) as again:
        assert again.post("/api/v1/auth/login", json=BODY).status_code == 400


def test_the_link_never_goes_to_an_address_a_new_device_set(
    app: FastAPI,
    coach_client: TestClient,
    stranger: TestClient,
    mailbox: list[Any],
    few: int,
) -> None:
    _change_email(stranger, THEIRS)
    _fill(app, few - 1)  # the stranger was one of the day
    mailbox.clear()
    with TestClient(app) as new:
        assert _refused(new).status_code == 400
        assert "data-new-device-sent" in _ask(new).text
    assert {m[0] for m in mailbox if LINK_RE.search(_text(m))} == {OWN}


def test_without_an_address_the_page_says_to_ask_the_administrator(
    app: FastAPI,
    coach_client: TestClient,
    mailbox: list[Any],
    db: Session,
    seed: Seed,
    few: int,
) -> None:
    coach = _coach(db, seed)
    coach.email = None
    db.commit()
    _fill(app, few)
    mailbox.clear()
    with TestClient(app) as new:
        page = _refused(new)
        assert "data-new-device-link" not in page.text and "data-new-device-ask-admin" in page.text
        assert _ask(new).status_code == 404
    assert not mailbox


def test_no_more_than_three_letters_a_day(
    app: FastAPI, coach_client: TestClient, mailbox: list[Any], few: int
) -> None:
    _fill(app, few)
    mailbox.clear()
    for n in range(4):
        with TestClient(app) as new:
            assert _refused(new).status_code == 400
            page = _ask(new)
            assert ("data-new-device-sent" in page.text) is (n < 3)
            assert ("data-new-device-limit" in page.text) is (n == 3)
    assert len([m for m in mailbox if LINK_RE.search(_text(m))]) == 3


def test_a_change_of_the_password_ends_the_link(
    app: FastAPI, coach_client: TestClient, mailbox: list[Any], few: int
) -> None:
    _fill(app, few)
    with TestClient(app) as new:
        _refused(new)
        _ask(new)
        link = _letter_link(mailbox)
        body = {"current_password": COACH_PASSWORD, "new_password": "Maple-Lantern-Quartz-29"}
        assert coach_client.post("/api/v1/auth/password", json=body).status_code in (200, 204)
        with TestClient(app) as guest:
            assert guest.get(link).status_code == 404
        assert _refused(new, "Maple-Lantern-Quartz-29").status_code == 400


def test_the_link_works_for_half_an_hour(
    app: FastAPI, coach_client: TestClient, mailbox: list[Any], db: Session, few: int
) -> None:
    _fill(app, few)
    with TestClient(app) as new:
        _refused(new)
        _ask(new)
        link = _letter_link(mailbox)
        db.rollback()
        late = utcnow() - timedelta(minutes=31)
        db.execute(text("UPDATE device_pass SET sent_at = :at"), {"at": late.isoformat(" ")})
        db.commit()
        with TestClient(app) as guest:
            assert guest.get(link).status_code == 404
        assert _refused(new).status_code == 400


def test_the_link_is_masked_in_the_access_log() -> None:
    import app.core.auth.router  # noqa: F401 - puts the filter on

    record = logging.LogRecord(
        "uvicorn.access",
        logging.INFO,
        "",
        0,
        '%s - "%s %s HTTP/%s" %d',
        ("127.0.0.1:1", "GET", "/login/new-device/" + "A" * 43, "1.1", 200),
        None,
    )
    for f in logging.getLogger("uvicorn.access").filters:
        f.filter(record)
    assert "A" * 43 not in record.getMessage() and "/login/new-device/***" in record.getMessage()


def test_an_answer_from_a_known_device_frees_the_day(
    app: FastAPI, coach_client: TestClient, mailbox: list[Any], db: Session, few: int
) -> None:
    _fill(app, few)
    with TestClient(app) as new:
        assert new.post("/api/v1/auth/login", json=BODY).status_code == 400
    assert _answer(coach_client, _devices(coach_client)[0]).status_code == 200
    with TestClient(app) as new:
        body = {"username": "coach", "password": "Sunflower-Kettle-58"}
        assert new.post("/api/v1/auth/login", json=body).status_code == 200
    db.rollback()
    assert db.scalar(select(func.count()).select_from(KnownDevice)) >= 2


# ---- the lock of «Підтвердьте, що це ви» ---------------------------------------------------------


def test_the_lock_of_confirming_again_says_how_long(
    app: FastAPI, coach_client: TestClient, db: Session, seed: Seed, settings: Settings
) -> None:
    _stale(db, seed.coach)
    data = {"secret": "Wrong-Horse-77", "next": "/"}
    for _ in range(settings.login_max_attempts):
        assert coach_client.post("/account/confirm", data=data).status_code == 400
    page = coach_client.post("/account/confirm", data=data)
    minutes = settings.login_lockout_minutes
    assert page.status_code == 400 and f"{minutes} хв" in page.text
    assert db.scalar(select(func.count()).select_from(UserSession)) >= 1
