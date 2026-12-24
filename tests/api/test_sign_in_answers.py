# ruff: noqa: F811 - the fixtures of test_sign_in_protection are imported and named as arguments
"""«Це не я» with several new devices, and the list of devices itself: the address and the
chat a device nobody vouched for set go back whichever device the answer is about, the
link for a new password never goes there, a crowd of new browsers neither pushes the
person's own browser out nor signs in without end."""

from __future__ import annotations

from datetime import timedelta
from typing import Any

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import func, select, update
from sqlalchemy.orm import Session

from app.core.auth import devices
from app.core.auth.devices import DEVICE_COOKIE
from app.core.auth.service import hash_token
from app.core.config import Settings
from app.core.db import utcnow
from app.core.models import AuditLog, KnownDevice, UserSession
from app.modules.notifications.reset_channel import TEST_TELEGRAM_OUTBOX
from tests.api.test_sign_in_protection import (  # noqa: F401
    ALARM_RE,
    FIREFOX,
    NEW_CHAT,
    NEW_PASSWORD,
    OLD_CHAT,
    RESET_RE,
    _actions,
    _alarm,
    _answer,
    _change_email,
    _chat,
    _coach,
    _devices,
    _link,
    _outbox,
    _press,
    _set_up,
    _text,
    _told,
    bot,
    mailbox,
    settings,
    stranger,
)
from tests.conftest import COACH_PASSWORD, Seed, page_csrf, web_login

BODY = {"username": "coach", "password": COACH_PASSWORD}
OWN = "coach@example.com"


def _links(mailbox: list[Any]) -> list[str]:
    return [m.group(1) for letter in mailbox if (m := ALARM_RE.search(_text(letter)))]


def _reset_letters(mailbox: list[Any]) -> list[str]:
    """The addresses a link for a new password went to."""
    return [m[0] for m in mailbox if RESET_RE.search(_text(m))]


# ---- an answer about one device, a change from another -------------------------------------


def test_the_letter_about_the_newest_device_puts_back_what_an_earlier_one_changed(
    app: FastAPI,
    coach_client: TestClient,
    stranger: TestClient,
    mailbox: list[Any],
    db: Session,
    seed: Seed,
) -> None:
    with TestClient(app) as third:
        web_login(third, "coach", COACH_PASSWORD)
        links = _links(mailbox)
        assert len(links) == 2
        _change_email(stranger, "other@example.net")  # from the earlier of the two
        mailbox.clear()
        with TestClient(app) as guest:
            path = links[-1]
            page = guest.post(path, data={"csrf_token": page_csrf(guest, path)}).text
    assert 'data-sign-in-alarm="sent"' in page
    assert _coach(db, seed).email == OWN
    # The link went to the address that stands, and nowhere else.
    assert _reset_letters(mailbox) == [OWN]
    assert ("other@example.net", True) not in _told(mailbox)
    assert ("other@example.net", False) in _told(mailbox)  # told that it lost the account
    # The other new device still waits for its answer: the page and the letter name it.
    assert "data-still-waiting" in page and "Firefox" in page
    letter = next(_text(m) for m in mailbox if RESET_RE.search(_text(m)))
    assert "Firefox" in letter and "ще чекають" in letter


def test_an_answer_in_the_program_about_the_newest_device_does_the_same(
    app: FastAPI,
    coach_client: TestClient,
    stranger: TestClient,
    mailbox: list[Any],
    db: Session,
    seed: Seed,
) -> None:
    with TestClient(app) as third:
        web_login(third, "coach", COACH_PASSWORD)
        _change_email(stranger, "other@example.net")
        later, first = _devices(coach_client)
        answer = _answer(coach_client, later)
        assert answer.status_code == 200, answer.text
        waiting = answer.json()["still_waiting"]
        assert [d["id"] for d in waiting] == [first] and "Firefox" in waiting[0]["device"]
        assert stranger.get("/api/v1/auth/me").status_code == 401
    assert _coach(db, seed).email == OWN
    assert _devices(coach_client) == [first]
    mailbox.clear()
    with TestClient(app) as c:
        c.post("/api/v1/auth/password/forgot", json={"identifier": "coach"})
    assert _reset_letters(mailbox) == [OWN]
    # The page says it too, where the notice of the other device stands.
    assert "data-new-device" in coach_client.get("/").text


def test_the_page_of_an_answer_in_the_program_says_that_others_wait(
    app: FastAPI, coach_client: TestClient, stranger: TestClient
) -> None:
    with TestClient(app) as third:
        web_login(third, "coach", COACH_PASSWORD)
        later, _first = _devices(coach_client)
        path = f"/account/devices/{later}/not-mine"
        data = {
            "current_password": COACH_PASSWORD,
            "new_password": NEW_PASSWORD,
            "confirm_password": NEW_PASSWORD,
            "csrf_token": page_csrf(coach_client, path),
        }
        page = coach_client.post(path, data=data).text
    assert "ще чекають" in page and "data-new-device" in page


def test_what_the_person_changed_from_a_known_device_stays(
    app: FastAPI,
    coach_client: TestClient,
    stranger: TestClient,
    mailbox: list[Any],
    db: Session,
    seed: Seed,
) -> None:
    _change_email(stranger, "other@example.net")
    _change_email(coach_client, "mine@example.com")
    with TestClient(app) as third:
        web_login(third, "coach", COACH_PASSWORD)
        _press(app, _links(mailbox)[-1])
    assert _coach(db, seed).email == "mine@example.com"


def test_a_chat_an_earlier_device_linked_gets_no_link(
    app: FastAPI,
    bot: None,
    coach_client: TestClient,
    stranger: TestClient,
    mailbox: list[Any],
    db: Session,
    seed: Seed,
) -> None:
    _link(db, coach_client, OLD_CHAT)
    _link(db, stranger, NEW_CHAT)
    with TestClient(app) as third:
        web_login(third, "coach", COACH_PASSWORD)
        TEST_TELEGRAM_OUTBOX.clear()
        _press(app, _links(mailbox)[-1])
    assert _chat(db, seed.coach) == OLD_CHAT
    assert [chat for chat, text in TEST_TELEGRAM_OUTBOX if RESET_RE.search(text)] == [OLD_CHAT]


def test_without_a_way_nobody_vouched_for_nothing_is_sent_and_the_page_says_whom_to_ask(
    app: FastAPI,
    coach_client: TestClient,
    mailbox: list[Any],
    db: Session,
    seed: Seed,
) -> None:
    """The account had no address; the only one it has was set from a new device."""
    seed.coach.email = None
    db.commit()
    with TestClient(app, headers={"User-Agent": FIREFOX}) as second:
        web_login(second, "coach", COACH_PASSWORD)
        _change_email(second, "other@example.net")
        with TestClient(app) as third:
            web_login(third, "coach", COACH_PASSWORD)  # its letter goes to that address
            mailbox.clear()
            with TestClient(app) as guest:
                path = _links_of(db, third)
                page = guest.post(path, data={"csrf_token": page_csrf(guest, path)}).text
    assert _coach(db, seed).email is None
    assert _reset_letters(mailbox) == []
    assert 'data-sign-in-alarm="change"' in page and "адміністратора" in page


def _links_of(db: Session, c: TestClient) -> str:
    """A working link «Це не я» of the device this browser signed in from (the letter with
    it went where the test cannot read it: the token is made anew)."""
    from secrets import token_urlsafe

    token = token_urlsafe(32)
    session_id = hash_token(c.cookies["scm_session"])
    device = db.scalar(select(UserSession.device_id).where(UserSession.id == session_id))
    db.execute(
        update(KnownDevice)
        .where(KnownDevice.id == device)
        .values(alarm_hash=hash_token(token), alarm_expires_at=utcnow() + timedelta(days=1))
    )
    db.commit()
    return devices.ALARM_PATH + token


# ---- no known device is left -----------------------------------------------------------------


def test_after_a_link_nobody_got_the_next_sign_in_is_noticed(
    app: FastAPI,
    coach_client: TestClient,
    stranger: TestClient,
    mailbox: list[Any],
    db: Session,
    seed: Seed,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The person signed in before the devices were remembered: no known device."""
    path = _alarm(mailbox)
    db.rollback()
    db.execute(update(UserSession).values(device_id=None))
    db.query(KnownDevice).filter(KnownDevice.noticed_at.is_(None)).delete()
    db.commit()
    with monkeypatch.context() as m:
        m.setattr("app.core.auth.reset.deliver", lambda *_a: False)
        with TestClient(app) as guest:
            r = guest.post(path, data={"csrf_token": page_csrf(guest, path)})
            assert 'data-sign-in-alarm="change"' in r.text
    mailbox.clear()
    assert _actions(db, "login_new_device") == 1
    with TestClient(app) as again:  # the old password works again
        assert again.post("/api/v1/auth/login", json=BODY).status_code == 200
    assert _actions(db, "login_new_device") == 2
    assert len(_links(mailbox)) == 1
    row = db.scalars(
        select(KnownDevice)
        .where(KnownDevice.user_id == seed.coach.id)
        .order_by(KnownDevice.created_at.desc())
    ).first()
    assert row is not None and row.noticed_at is not None and row.answered_at is None


def test_after_a_link_that_was_sent_the_person_comes_back_in_silence(
    app: FastAPI,
    coach_client: TestClient,
    stranger: TestClient,
    mailbox: list[Any],
    db: Session,
    seed: Seed,
) -> None:
    path = _alarm(mailbox)
    db.rollback()
    db.execute(update(UserSession).values(device_id=None))
    db.query(KnownDevice).filter(KnownDevice.noticed_at.is_(None)).delete()
    db.commit()
    mailbox.clear()
    _press(app, path)
    link = next(m for letter in mailbox if (m := RESET_RE.search(_text(letter))))
    mailbox.clear()
    with TestClient(app) as own:
        body = {"token": link.group(0).rsplit("/", 1)[1], "new_password": NEW_PASSWORD}
        assert own.post("/api/v1/auth/password/reset", json=body).status_code == 204
        body = {"username": "coach", "password": NEW_PASSWORD}
        assert own.post("/api/v1/auth/login", json=body).status_code == 200
    assert _links(mailbox) == []


# ---- the list of devices ---------------------------------------------------------------------


def _own_row(db: Session, seed: Seed, c: TestClient) -> str | None:
    own = devices.device_hash(seed.coach.id, c.cookies.get(DEVICE_COOKIE) or "")
    db.rollback()
    return db.scalar(select(KnownDevice.id).where(KnownDevice.token_hash == own))


def test_new_browsers_never_push_a_known_one_out(
    app: FastAPI, coach_client: TestClient, db: Session, seed: Seed
) -> None:
    """Each of them came back many times; the person's own browser signed in once."""
    old = utcnow() - timedelta(days=3)
    for n in range(devices.MAX_DEVICES + 4):
        db.add(
            KnownDevice(
                user_id=seed.coach.id,
                token_hash=hash_token(str(n)),
                kind="x",
                created_at=old,
                noticed_at=old,
                last_seen_at=utcnow(),
                sign_ins=9,
            )
        )
    db.execute(update(KnownDevice).where(KnownDevice.noticed_at.is_(None)).values(last_seen_at=old))
    db.commit()
    with TestClient(app) as c:
        assert c.post("/api/v1/auth/login", json=BODY).status_code == 200
    assert _own_row(db, seed, coach_client)
    left = db.scalar(select(func.count()).where(KnownDevice.user_id == seed.coach.id)) or 0
    assert left <= devices.MAX_DEVICES
    # The session of the known browser still answers about the one that came now.
    assert len(_devices(coach_client)) == 1


def test_a_known_device_goes_only_when_all_are_known(
    app: FastAPI, coach_client: TestClient, db: Session, seed: Seed
) -> None:
    old = utcnow() - timedelta(days=3)
    for n in range(devices.MAX_DEVICES):
        db.add(
            KnownDevice(
                user_id=seed.coach.id,
                token_hash=hash_token(str(n)),
                kind="x",
                created_at=old,
                last_seen_at=old - timedelta(days=n),
            )
        )
    db.commit()
    with TestClient(app) as c:
        assert c.post("/api/v1/auth/login", json=BODY).status_code == 200
        # The new one is not vouched for yet: nothing known is dropped for it.
        count = select(func.count()).where(KnownDevice.user_id == seed.coach.id)
        assert db.scalar(count) == devices.MAX_DEVICES + 2
        (device,) = _devices(coach_client)
        assert coach_client.post(f"/api/v1/auth/devices/{device}/mine").status_code == 204
    with TestClient(app) as c:
        assert c.post("/api/v1/auth/login", json=BODY).status_code == 200
    db.rollback()
    assert _own_row(db, seed, coach_client)  # used lately


def test_no_more_new_browsers_in_a_day_than_the_limit(
    app: FastAPI,
    coach_client: TestClient,
    mailbox: list[Any],
    db: Session,
    seed: Seed,
    settings: Settings,
) -> None:
    limit = settings.new_devices_per_day
    assert limit == 10
    for _ in range(limit):
        with TestClient(app) as c:
            assert c.post("/api/v1/auth/login", json=BODY).status_code == 200
    mailbox.clear()
    sessions = db.scalar(select(func.count()).select_from(UserSession))
    for _ in range(3):
        with TestClient(app) as c:
            r = c.post("/api/v1/auth/login", json=BODY)
            assert (r.status_code, r.json()["code"]) == (400, "auth.login.too_many_devices")
            assert "scm_session" not in c.cookies
            page = c.post(
                "/login",
                data={**BODY, "csrf_token": page_csrf(c), "next": "/"},
                follow_redirects=False,
            )
            assert page.status_code == 400 and "data-login-error" in page.text
    db.rollback()
    assert db.scalar(select(func.count()).select_from(UserSession)) == sessions
    # One message about it, without a link, however many came.
    assert _told(mailbox) == {(OWN, False)} and len(mailbox) == 1
    assert "нових пристроїв" in _text(mailbox[0])
    refused = select(func.count()).where(AuditLog.action == "login_locked")
    assert db.scalar(refused) == 6
    # The right password was no wrong try, and a browser the account knows works.
    known = {DEVICE_COOKIE: coach_client.cookies[DEVICE_COOKIE]}
    with TestClient(app, cookies=known) as own:
        assert own.post("/api/v1/auth/login", json=BODY).status_code == 200
    assert len(_devices(coach_client)) == limit
    # A day later a new browser signs in again.
    db.rollback()
    for row in db.scalars(select(KnownDevice)):
        row.created_at -= timedelta(hours=25)
    db.commit()
    with TestClient(app) as c:
        assert c.post("/api/v1/auth/login", json=BODY).status_code == 200


def test_the_limit_does_not_count_the_first_browser_of_an_account(
    app: FastAPI, db: Session, seed: Seed, settings: Settings
) -> None:
    with TestClient(app) as c:
        assert c.post("/api/v1/auth/login", json=BODY).status_code == 200
    db.rollback()
    row = db.scalars(select(KnownDevice)).one()
    assert row.noticed_at is None and row.trusted
