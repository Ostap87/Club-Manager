"""The protection of the sign-in: two-step sign-in for administrators with days to set it
up, the notice about a new device with «Це не я», and confirming again before what matters.
Written from the side that must be refused, and for nobody being locked out."""

from __future__ import annotations

import re
import shutil
from collections.abc import Callable, Iterator
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import func, select, update
from sqlalchemy.orm import Session

from app.core.auth import devices, page_notices, totp
from app.core.auth.confirm import CONFIRM_FIELD
from app.core.auth.devices import DEVICE_COOKIE
from app.core.auth.second_step import GRACE_DAYS
from app.core.auth.service import AuthService, hash_token
from app.core.auth.twofactor import TwoFactorService
from app.core.config import Settings
from app.core.context import Actor
from app.core.db import get_db, utcnow
from app.core.models import (
    AuditLog,
    InstallationMark,
    KnownDevice,
    PasswordReset,
    Role,
    User,
    UserSession,
)
from app.core.options import STAFF_SECOND_STEP, ClubOptions
from app.modules.notifications.outgoing import TEST_OUTBOX
from app.modules.notifications.settings import get_notify_settings
from tests.conftest import (
    ADMIN_PASSWORD,
    COACH_PASSWORD,
    Seed,
    add_user,
    make_settings,
    page_csrf,
    web_login,
)

PUBLIC = "https://club.example"
ALARM_RE = re.compile(re.escape(PUBLIC) + r"(/sign-in/not-me/[A-Za-z0-9_-]+)")
RESET_RE = re.compile(re.escape(PUBLIC) + r"/password/reset/[A-Za-z0-9_-]+")
FIREFOX = "Mozilla/5.0 (X11; Linux x86_64; rv:140.0) Gecko/20100101 Firefox/140.0"


@pytest.fixture
def settings(tmp_path: Path, template_db: Path) -> Settings:
    data_dir = tmp_path / "data"
    data_dir.mkdir()
    shutil.copy(template_db, data_dir / "scm.db")
    return make_settings(data_dir, public_url=PUBLIC)


@pytest.fixture(autouse=True)
def _outbox() -> Iterator[None]:
    TEST_OUTBOX.clear()
    get_notify_settings.cache_clear()
    yield
    TEST_OUTBOX.clear()
    get_notify_settings.cache_clear()


def _ask_staff(db: Session, seed: Seed) -> None:
    """The club switches «Обов'язковий другий крок для працівників» on."""
    actor = Actor(seed.admin.id, "Admin", seed.club.id, Role.ADMIN, is_superadmin=True)
    ClubOptions(db, seed.club.id).set(STAFF_SECOND_STEP, True, actor)
    db.commit()


def _upgraded(db: Session, days_ago: float) -> None:
    """The program was upgraded this long ago."""
    at = utcnow() - timedelta(days=days_ago)
    db.execute(update(InstallationMark).values(at=at))
    db.commit()


def _stale(db: Session, user: User) -> None:
    """The person's sessions were confirmed eleven minutes ago."""
    at = utcnow() - timedelta(minutes=11)
    db.execute(update(UserSession).where(UserSession.user_id == user.id).values(confirmed_at=at))
    db.commit()


def _actions(db: Session, action: str) -> int:
    db.rollback()
    return db.scalar(select(func.count()).where(AuditLog.action == action)) or 0


def _code(secret: str, offset: int = 0) -> str:
    return totp.code_at(secret, totp.current_step() + offset)


def _set_up(c: TestClient) -> tuple[str, list[str]]:
    r = c.post("/api/v1/auth/2fa/setup", json={})
    assert r.status_code == 200, r.text
    secret = r.json()["secret"]
    r = c.post("/api/v1/auth/2fa/confirm", json={"code": _code(secret)})
    assert r.status_code == 200, r.text
    return secret, r.json()["recovery_codes"]


def _password_step(c: TestClient, username: str, password: str) -> str:
    data = {"username": username, "password": password, "csrf_token": page_csrf(c), "next": "/"}
    r = c.post("/login", data=data, follow_redirects=False)
    assert r.status_code == 303, r.text
    return r.headers["location"]


# ---- 1. two-step sign-in is obligatory for administrators --------------------------------


def test_in_the_first_days_an_administrator_works_and_is_reminded(
    admin_client: TestClient, db: Session, seed: Seed
) -> None:
    _upgraded(db, 2)
    page = admin_client.get("/")
    assert page.status_code == 200 and 'data-second-step="due"' in page.text
    status = admin_client.get("/api/v1/auth/2fa").json()
    assert status["required"] is True and status["enabled"] is False
    due = datetime.fromisoformat(status["due_at"])
    assert due - utcnow() > timedelta(days=GRACE_DAYS - 3)
    # "Remind tomorrow" hides it for today only.
    admin_client.post("/account/2fa/later")
    assert "data-second-step" not in admin_client.get("/").text


def test_the_last_days_cannot_be_put_off(admin_client: TestClient, db: Session, seed: Seed) -> None:
    _upgraded(db, GRACE_DAYS - 2)
    admin_client.post("/account/2fa/later")
    page = admin_client.get("/admin/users").text
    assert 'data-second-step="due"' in page and "/account/2fa/later" not in page


def test_after_the_days_an_open_session_is_led_to_the_setup_and_nowhere_else(
    admin_client: TestClient, db: Session, seed: Seed
) -> None:
    _upgraded(db, GRACE_DAYS + 1)
    r = admin_client.get("/admin/users", follow_redirects=False)
    assert r.status_code == 303 and r.headers["location"] == "/account/2fa"
    r = admin_client.get("/api/v1/admin/users")
    assert (r.status_code, r.json()["detail"]) == (403, "two_factor_setup_required")
    r = admin_client.get("/athletes", headers={"HX-Request": "true"})
    assert r.headers["HX-Redirect"] == "/account/2fa"
    page = admin_client.get("/account/2fa").text
    assert "data-qr" in page and 'action="/logout"' in page  # a way out without a phone
    # The password can be changed meanwhile, and the setup gives everything back.
    assert admin_client.get("/account/password").status_code == 200
    _secret, codes = _set_up(admin_client)
    assert len(codes) == 10
    assert admin_client.get("/api/v1/admin/users").status_code == 200


def test_the_web_setup_shows_the_codes_once_with_print_and_copy_and_leads_on(
    admin_client: TestClient, db: Session, seed: Seed
) -> None:
    _upgraded(db, GRACE_DAYS + 1)
    page = admin_client.get("/account/2fa").text
    secret = re.search(r'data-copy="([A-Z2-7]{16,})"', page)
    assert secret
    r = admin_client.post("/account/2fa/confirm", data={"code": _code(secret.group(1))})
    assert "data-recovery-codes" in r.text
    assert "data-print" in r.text and "data-copy-codes" in r.text
    assert 'href="/" class="btn btn-primary"' in r.text
    assert "data-recovery-codes" not in admin_client.get("/account/2fa").text


def test_after_the_days_the_right_password_leads_to_the_setup_not_to_a_refusal(
    app: FastAPI, db: Session, seed: Seed
) -> None:
    _upgraded(db, GRACE_DAYS + 1)
    with TestClient(app) as c:
        assert _password_step(c, "admin", ADMIN_PASSWORD) == "/account/2fa"
        assert c.get("/api/v1/auth/me").status_code == 401
        assert "data-qr" in c.get("/account/2fa").text
        _set_up(c)
        assert c.get("/api/v1/auth/me").status_code == 200
        assert c.get("/api/v1/admin/users").status_code == 200


def test_the_rule_does_not_touch_the_coach_until_the_club_asks(
    app: FastAPI, coach_client: TestClient, db: Session, seed: Seed
) -> None:
    _upgraded(db, 400)
    assert 'data-second-step="invite"' in coach_client.get("/").text
    assert coach_client.get("/api/v1/auth/2fa").json()["required"] is False
    coach_client.post("/account/2fa/later")
    assert "data-second-step" not in coach_client.get("/").text

    _ask_staff(db, seed)
    status = coach_client.get("/api/v1/auth/2fa").json()
    assert status["required"] is True and status["due_at"]
    assert 'data-second-step="due"' in coach_client.get("/account/password").text

    db.connection().exec_driver_sql(
        "UPDATE club_option SET updated_at = '2020-01-01 00:00:00' WHERE key = ?",
        (STAFF_SECOND_STEP,),
    )
    db.commit()
    r = coach_client.get("/", follow_redirects=False)
    assert r.headers["location"] == "/account/2fa"


def test_the_reminder_stands_on_the_page_the_person_starts_on(
    coach_client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A coach with trainings today starts on a module's page, not on the dashboard."""
    assert "data-second-step" not in coach_client.get("/help").text
    monkeypatch.setattr(page_notices, "start_page", lambda *_: "/help")
    assert 'data-second-step="invite"' in coach_client.get("/help").text
    assert "data-second-step" not in coach_client.get("/help/account").text


def test_a_parent_is_never_asked(app: FastAPI, db: Session, seed: Seed) -> None:
    add_user(db, seed.club, "parent", COACH_PASSWORD, Role.ATHLETE)
    _upgraded(db, 400)
    _ask_staff(db, seed)
    with TestClient(app) as c:
        web_login(c, "parent", COACH_PASSWORD)
        assert "data-second-step" not in c.get("/", follow_redirects=True).text
        assert c.get("/api/v1/auth/2fa").json()["required"] is False


def test_without_the_mark_the_days_begin_anew(
    admin_client: TestClient, db: Session, seed: Seed
) -> None:
    """A row removed by hand, or a copy restored from before the upgrade, locks nobody out."""
    db.execute(InstallationMark.__table__.delete())
    db.commit()
    assert admin_client.get("/api/v1/admin/users").status_code == 200


def test_the_command_on_the_computer_lets_the_only_administrator_back(
    app: FastAPI, admin_client: TestClient, db: Session, seed: Seed, settings: Settings
) -> None:
    _set_up(admin_client)
    _upgraded(db, GRACE_DAYS + 1)
    db.refresh(seed.admin)
    TwoFactorService(db, settings).reset_by_cli(seed.admin)
    assert admin_client.get("/api/v1/auth/me").status_code == 401  # the lost phone is out
    row = db.scalars(select(AuditLog).where(AuditLog.action == "2fa_reset")).one()
    assert (row.club_id, row.summary) == (seed.club.id, "cli")
    with TestClient(app) as c:
        assert _password_step(c, "admin", ADMIN_PASSWORD) == "/account/2fa"
        _set_up(c)
        assert c.get("/api/v1/admin/users").status_code == 200


def test_a_new_phone_needs_the_password_and_a_code(
    admin_client: TestClient, db: Session, seed: Seed
) -> None:
    secret, codes = _set_up(admin_client)
    url = "/api/v1/auth/2fa/replace"
    bad = admin_client.post(url, json={"password": ADMIN_PASSWORD, "code": "000000"})
    assert bad.status_code == 400
    bad = admin_client.post(url, json={"password": "Wrong-Horse-77", "code": codes[0]})
    assert bad.status_code == 400
    assert _actions(db, "confirm_failed") == 2
    r = admin_client.post(url, json={"password": ADMIN_PASSWORD, "code": codes[0]})
    assert r.status_code == 200 and r.json()["secret"] != secret
    r = admin_client.post("/api/v1/auth/2fa/confirm", json={"code": _code(r.json()["secret"])})
    assert r.status_code == 200 and not set(r.json()["recovery_codes"]) & set(codes)


# ---- 2. a sign-in from a new device --------------------------------------------------------


@pytest.fixture
def mailbox(admin_client: TestClient, db: Session, seed: Seed) -> list[Any]:
    """The club sends letters; the coach has an address. Returns the letters sent."""
    r = admin_client.post(
        "/admin/club-mail",
        data={"preset": "gmail", "address": "club@example.com", "password": "abcd efgh ijkl mnop"},
        follow_redirects=False,
    )
    assert r.status_code == 303, r.text
    seed.coach.email = "coach@example.com"
    db.commit()
    TEST_OUTBOX.clear()
    return TEST_OUTBOX


def _text(letter: Any) -> str:
    part = letter.get_body(preferencelist=("plain",)) if hasattr(letter, "get_body") else None
    return part.get_content() if part is not None else str(letter)


def _alarm(mailbox: list[Any]) -> str:
    found = [m.group(1) for letter in mailbox if (m := ALARM_RE.search(_text(letter)))]
    assert found, "no letter with the link"
    return found[-1]


@pytest.fixture
def stranger(app: FastAPI, coach_client: TestClient, mailbox: list[Any]) -> Iterator[TestClient]:
    """Somebody signed in to the coach's account from another browser."""
    with TestClient(app, headers={"User-Agent": FIREFOX}) as c:
        web_login(c, "coach", COACH_PASSWORD)
        yield c


def test_a_new_device_is_told_a_known_one_is_silent(
    app: FastAPI, coach_client: TestClient, stranger: TestClient, mailbox: list[Any], db: Session
) -> None:
    assert len(mailbox) == 1
    text = _text(mailbox[0])
    assert "Firefox" in text and "coach" in text and "testclient" not in text  # no address
    assert _actions(db, "login_new_device") == 1
    # The same browser again, twice: silence.
    for _ in range(2):
        stranger.cookies.delete("scm_session")
        stranger.headers.pop("X-CSRF-Token", None)
        web_login(stranger, "coach", COACH_PASSWORD)
    assert len(mailbox) == 1
    # Only a hash is kept, bound to the account.
    token = stranger.cookies.get(DEVICE_COOKIE)
    assert token
    hashes = set(db.scalars(select(KnownDevice.token_hash)))
    assert token not in hashes and hash_token(token) not in hashes
    assert devices.device_hash(db.scalars(select(KnownDevice.user_id)).all()[-1], token) in hashes


def test_the_first_sign_in_after_the_upgrade_is_silent(
    coach_client: TestClient, db: Session
) -> None:
    assert _actions(db, "login_new_device") == 0
    assert db.scalar(select(func.count()).select_from(KnownDevice)) == 1


def test_many_new_devices_do_not_flood(
    app: FastAPI, coach_client: TestClient, mailbox: list[Any], db: Session, seed: Seed
) -> None:
    for _ in range(6):
        with TestClient(app) as c:
            r = c.post("/api/v1/auth/login", json={"username": "coach", "password": COACH_PASSWORD})
            assert r.status_code == 200
    assert len(mailbox) == devices.MAX_MESSAGES
    # The browser the person uses is not pushed out by them.
    for _ in range(devices.MAX_DEVICES + 3):
        db.add(KnownDevice(user_id=seed.coach.id, token_hash=hash_token(str(_)), kind="x"))
    db.commit()
    own = devices.device_hash(seed.coach.id, coach_client.cookies.get(DEVICE_COOKIE) or "")
    assert db.scalar(select(KnownDevice.id).where(KnownDevice.token_hash == own))


def test_two_sign_ins_of_one_browser_at_once_are_one_device(
    app: FastAPI, coach_client: TestClient, db: Session
) -> None:
    token = "A" * 43

    def sign_in(_: int) -> int:
        with TestClient(app, cookies={DEVICE_COOKIE: token}) as c:
            body = {"username": "coach", "password": COACH_PASSWORD}
            return c.post("/api/v1/auth/login", json=body).status_code

    with ThreadPoolExecutor(3) as pool:
        assert list(pool.map(sign_in, range(3))) == [200, 200, 200]
    assert db.scalar(select(func.count()).select_from(KnownDevice)) == 2


def test_opening_the_link_changes_nothing_the_button_ends_every_session(
    app: FastAPI, coach_client: TestClient, stranger: TestClient, mailbox: list[Any], db: Session
) -> None:
    path = _alarm(mailbox)
    with TestClient(app) as guest:
        for _ in range(2):  # mail programs open links by themselves
            page = guest.get(path)
            assert page.status_code == 200 and 'data-sign-in-alarm="ask"' in page.text
            assert page.headers["Referrer-Policy"] == "no-referrer"
        assert stranger.get("/api/v1/auth/me").status_code == 200
        assert guest.post(path).status_code == 403  # no CSRF token
        assert stranger.get("/api/v1/auth/me").status_code == 200

        csrf = page_csrf(guest, path)
        mailbox.clear()
        r = guest.post(path, data={"csrf_token": csrf})
        assert 'data-sign-in-alarm="sent"' in r.text
        assert "/password/reset/" not in r.text  # never shown to whoever has the letter
        assert stranger.get("/api/v1/auth/me").status_code == 401
        assert coach_client.get("/api/v1/auth/me").status_code == 401
        assert len(mailbox) == 1 and RESET_RE.search(_text(mailbox[0]))
        # The old password is dead, for the stranger too.
        body = {"username": "coach", "password": COACH_PASSWORD}
        assert guest.post("/api/v1/auth/login", json=body).status_code == 400
        # Once only.
        assert guest.get(path).status_code == 404
        assert guest.post(path, data={"csrf_token": csrf}).status_code == 404
        reset = RESET_RE.search(_text(mailbox[0]))
        assert reset
        new = "Sunflower-Kettle-58"
        r = guest.post(
            reset.group(0).removeprefix(PUBLIC),
            data={"new_password": new, "confirm_password": new, "csrf_token": csrf},
            follow_redirects=False,
        )
        assert r.status_code == 303
        r = guest.post("/api/v1/auth/login", json={"username": "coach", "password": new})
        assert r.status_code == 200
    assert _actions(db, "login_not_mine") == 1


def test_the_link_is_refused_to_another_account_and_after_its_time(
    app: FastAPI, admin_client: TestClient, stranger: TestClient, mailbox: list[Any], db: Session
) -> None:
    path = _alarm(mailbox)
    assert admin_client.get(path).status_code == 403
    assert admin_client.post(path).status_code == 403
    assert stranger.get("/api/v1/auth/me").status_code == 200
    db.execute(update(KnownDevice).values(alarm_expires_at=utcnow() - timedelta(minutes=1)))
    db.commit()
    with TestClient(app) as guest:
        assert guest.get(path).status_code == 404
        csrf = page_csrf(guest)
        assert guest.post(path, data={"csrf_token": csrf}).status_code == 404
        assert guest.get("/sign-in/not-me/nothing").status_code == 404
    assert stranger.get("/api/v1/auth/me").status_code == 200


def test_the_button_pressed_twice_at_once_acts_once(
    app: FastAPI, stranger: TestClient, mailbox: list[Any], db: Session, settings: Settings
) -> None:
    token = _alarm(mailbox).rsplit("/", 1)[1]

    def press(_: int) -> bool | None:
        with get_db().session() as own:
            return devices.raise_alarm(own, settings, token, "")

    with ThreadPoolExecutor(2) as pool:
        assert sorted(str(r) for r in pool.map(press, range(2))) == ["None", "True"]
    assert db.scalar(select(func.count()).select_from(PasswordReset)) == 1


def test_when_no_letter_can_go_out_the_old_password_still_works(
    app: FastAPI,
    stranger: TestClient,
    mailbox: list[Any],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    path = _alarm(mailbox)
    monkeypatch.setattr("app.core.auth.reset.deliver", lambda *_a: False)
    with TestClient(app) as guest:
        r = guest.post(path, data={"csrf_token": page_csrf(guest, path)})
        assert 'data-sign-in-alarm="change"' in r.text
        assert stranger.get("/api/v1/auth/me").status_code == 401
        body = {"username": "coach", "password": COACH_PASSWORD}
        assert guest.post("/api/v1/auth/login", json=body).status_code == 200


def test_the_notice_stands_on_the_known_device_not_on_the_new_one(
    coach_client: TestClient, stranger: TestClient, admin_client: TestClient, db: Session
) -> None:
    page = coach_client.get("/").text
    device = re.search(r'data-new-device="([^"]+)"', page)
    assert device
    assert "data-new-device" not in stranger.get("/").text
    # Whoever signed in with a stolen password cannot vouch for it, nor can another account.
    url = f"/api/v1/auth/devices/{device.group(1)}/mine"
    assert stranger.get("/api/v1/auth/devices/new").json() == []
    assert stranger.post(url).status_code == 404
    assert stranger.post(url.replace("/mine", "/not-mine")).status_code == 404
    assert admin_client.post(url).status_code == 404
    assert len(coach_client.get("/api/v1/auth/devices/new").json()) == 1
    assert coach_client.post(url).status_code == 204
    assert "data-new-device" not in coach_client.get("/").text
    assert coach_client.post(url).status_code == 404


def test_not_mine_in_the_program_ends_the_other_sessions_and_asks_a_new_password(
    coach_client: TestClient, stranger: TestClient, mailbox: list[Any]
) -> None:
    path = _alarm(mailbox)
    device = coach_client.get("/api/v1/auth/devices/new").json()[0]["id"]
    r = coach_client.post(f"/account/devices/{device}/not-mine", follow_redirects=False)
    assert r.headers["location"] == "/account/password"
    assert stranger.get("/api/v1/auth/me").status_code == 401
    assert coach_client.get("/", follow_redirects=False).headers["location"] == "/account/password"
    assert coach_client.get(path).status_code == 404
    new = "Sunflower-Kettle-58"
    data = {"current_password": COACH_PASSWORD, "new_password": new, "confirm_password": new}
    r = coach_client.post("/account/password", data=data, follow_redirects=False)
    assert r.status_code == 303
    assert coach_client.get("/").status_code == 200


def test_the_device_cookie_of_one_account_says_nothing_about_another(
    app: FastAPI, admin_client: TestClient, coach_client: TestClient, db: Session, seed: Seed
) -> None:
    """One browser, two accounts: the hash in the database differs."""
    token = coach_client.cookies.get(DEVICE_COOKIE) or ""
    with TestClient(app, cookies={DEVICE_COOKIE: token}) as c:
        web_login(c, "admin", ADMIN_PASSWORD)
    assert devices.device_hash(seed.admin.id, token) != devices.device_hash(seed.coach.id, token)
    assert _actions(db, "login_new_device") == 1


# ---- 3. passwords ------------------------------------------------------------------------------


def test_a_guessable_password_is_refused_wherever_it_is_set(
    admin_client: TestClient, coach_client: TestClient, seed: Seed
) -> None:
    body = {"current_password": COACH_PASSWORD, "new_password": "Test-Club-2026"}  # the club
    r = coach_client.post("/api/v1/auth/password", json=body)
    assert r.status_code == 400 and "auth.password.common" in r.text
    r = admin_client.post(
        f"/api/v1/admin/users/{seed.coach.id}/password", json={"password": "Password2026!"}
    )
    assert r.status_code == 422, r.text
    # A password from before the rule goes on working.
    with TestClient(admin_client.app) as c:
        web_login(c, "coach", COACH_PASSWORD)


# ---- 4. confirming again ------------------------------------------------------------------------


def test_the_api_says_what_to_do_and_passes_after_it(
    admin_client: TestClient, db: Session, seed: Seed
) -> None:
    url = f"/api/v1/admin/users/{seed.coach.id}/revoke-sessions"
    assert admin_client.post(url).status_code == 200  # just signed in
    _stale(db, seed.admin)
    r = admin_client.post(url)
    assert r.status_code == 403
    assert r.json()["detail"] == "confirmation_required"
    confirm = r.json()["confirm_url"]
    assert admin_client.get(confirm).json() == {"confirmed": False, "until": None}
    r = admin_client.post(confirm, json={"secret": "Wrong-Horse-77"})
    assert r.status_code == 400
    assert admin_client.post(url).status_code == 403
    r = admin_client.post(confirm, json={"secret": ADMIN_PASSWORD})
    assert r.status_code == 200 and r.json()["confirmed"] is True
    assert admin_client.post(url).status_code == 200


def test_a_session_from_before_the_upgrade_goes_on_and_is_asked(
    admin_client: TestClient, db: Session, seed: Seed
) -> None:
    db.execute(update(UserSession).values(confirmed_at=None, device_id=None))
    db.commit()
    assert admin_client.get("/admin/users").status_code == 200
    r = admin_client.put(
        "/api/v1/admin/permissions",
        json={"user_id": seed.coach.id, "resource": "athletes", "level": "read"},
    )
    assert r.json()["detail"] == "confirmation_required"


def test_confirming_is_for_one_session_only(
    app: FastAPI, admin_client: TestClient, db: Session, seed: Seed
) -> None:
    with TestClient(app) as other:
        web_login(other, "admin", ADMIN_PASSWORD)
        _stale(db, seed.admin)
        admin_client.post("/api/v1/auth/confirm", json={"secret": ADMIN_PASSWORD})
        assert admin_client.get("/api/v1/auth/confirm").json()["confirmed"] is True
        assert other.get("/api/v1/auth/confirm").json()["confirmed"] is False


def test_a_code_confirms_once(admin_client: TestClient, db: Session, seed: Seed) -> None:
    secret, codes = _set_up(admin_client)
    _stale(db, seed.admin)
    code = _code(secret, 1)
    for good in (code, codes[0]):
        assert admin_client.post("/api/v1/auth/confirm", json={"secret": good}).status_code == 200
        _stale(db, seed.admin)
        assert admin_client.post("/api/v1/auth/confirm", json={"secret": good}).status_code == 400


def test_a_code_used_at_once_in_two_requests_counts_for_one(
    app: FastAPI, admin_client: TestClient, db: Session, seed: Seed
) -> None:
    secret, _codes = _set_up(admin_client)
    _stale(db, seed.admin)
    code = _code(secret, 1)

    def send(_: int) -> int:
        return admin_client.post("/api/v1/auth/confirm", json={"secret": code}).status_code

    with ThreadPoolExecutor(2) as pool:
        assert sorted(pool.map(send, range(2))) == [200, 400]


def test_wrong_tries_are_limited_like_the_sign_in(
    app: FastAPI, admin_client: TestClient, db: Session, seed: Seed, settings: Settings
) -> None:
    _stale(db, seed.admin)
    keys = [
        admin_client.post("/api/v1/auth/confirm", json={"secret": "Wrong-Horse-77"}).json()["code"]
        for _ in range(settings.login_max_attempts + 1)
    ]
    assert keys[0] == "auth.confirm.wrong" and keys[-1] == "auth.login.locked"
    r = admin_client.post("/api/v1/auth/confirm", json={"secret": ADMIN_PASSWORD})
    assert r.json()["code"] == "auth.login.locked"
    assert admin_client.get("/admin/users").status_code == 200  # the session itself lives
    assert _actions(db, "confirm_failed") == settings.login_max_attempts


def test_without_scripts_the_filled_form_is_not_lost(
    admin_client: TestClient, db: Session, seed: Seed
) -> None:
    _stale(db, seed.admin)
    data = {"display_name": 'Нове "ім\'я" <b>', "role": "coach", "username": "newcoach"}
    data["password"] = "Sunflower-Kettle-58"
    r = admin_client.post("/admin/users", data=data)
    assert r.status_code == 403 and "data-confirm-again-page" in r.text
    assert "<b>" not in r.text.split("data-confirm-again-page")[1]
    assert r.headers["Cache-Control"] == "no-store"
    assert db.scalar(select(User).where(User.username == "newcoach")) is None
    r = admin_client.post("/admin/users", data={**data, CONFIRM_FIELD: "Wrong-Horse-77"})
    assert r.status_code == 400 and 'value="newcoach"' in r.text
    r = admin_client.post(
        "/admin/users", data={**data, CONFIRM_FIELD: ADMIN_PASSWORD}, follow_redirects=False
    )
    assert r.status_code in (200, 303), r.text
    db.rollback()
    made = db.scalar(select(User).where(User.username == "newcoach"))
    assert made is not None and made.display_name == data["display_name"]


def test_a_download_asks_and_goes_on_and_never_leaves_the_site(
    admin_client: TestClient, db: Session, seed: Seed
) -> None:
    _stale(db, seed.admin)
    r = admin_client.get("/athletes/export.csv?q=a%26b", follow_redirects=False)
    assert r.status_code == 303
    assert r.headers["location"] == "/account/confirm?next=%2Fathletes%2Fexport.csv%3Fq%3Da%2526b"
    assert "data-confirm-again-page" in admin_client.get(r.headers["location"]).text
    r = admin_client.post(
        "/account/confirm",
        data={"secret": ADMIN_PASSWORD, "next": "//evil.example/x"},
        follow_redirects=False,
    )
    assert r.headers["location"] == "/"
    r = admin_client.get("/account/confirm?next=/athletes/export.csv", follow_redirects=False)
    assert r.headers["location"] == "/athletes/export.csv"
    assert admin_client.get("/athletes/export.csv").status_code == 200


STALE_CALLS: list[tuple[str, str, Callable[[Seed], dict[str, Any]]]] = [
    ("post", "/admin/permissions", lambda s: {"user_id": s.coach.id}),
    ("post", "/admin/permissions/roles", lambda s: {}),
    ("post", "/admin/admin-rights", lambda s: {}),
    ("post", "/admin/users/{coach}/password", lambda s: {}),
    ("post", "/admin/users/{coach}/sessions/revoke", lambda s: {}),
    ("post", "/admin/users/{coach}/delete", lambda s: {}),
    ("post", "/admin/2fa/{coach}/reset", lambda s: {}),
    ("post", "/admin/invitations", lambda s: {"role": "admin", "display_name": "X"}),
    ("post", "/admin/options", lambda s: {"key": STAFF_SECOND_STEP, "value": "true"}),
    ("post", "/admin/options/reset", lambda s: {"key": STAFF_SECOND_STEP}),
    ("post", "/athletes/csv", lambda s: {}),
    ("post", "/exchange/export", lambda s: {}),
    ("get", "/admin/audit/export", lambda s: {}),
    ("get", "/admin/backups/scm-backup-20260101-030000.zip/download", lambda s: {}),
    ("get", "/helpers/export.csv", lambda s: {}),
    ("get", "/membership/summary.csv", lambda s: {}),
    ("get", "/reports/export.csv", lambda s: {}),
]


def test_every_sensitive_action_asks_again(
    admin_client: TestClient, db: Session, seed: Seed
) -> None:
    _stale(db, seed.admin)
    before = db.scalar(select(func.count()).select_from(User))
    for method, path, data in STALE_CALLS:
        url = path.replace("{coach}", seed.coach.id)
        kw: dict[str, Any] = {"data": data(seed)} if method == "post" else {}
        r = admin_client.request(method, url, headers={"HX-Request": "true"}, **kw)
        assert (r.status_code, r.headers.get("X-Confirm-Again")) == (403, "1"), url
    assert db.scalar(select(func.count()).select_from(User)) == before
    # What concerns nobody's rights is not in the way.
    r = admin_client.post("/admin/invitations", data={"role": "parent", "display_name": "X"})
    assert "X-Confirm-Again" not in r.headers and "data-confirm-again-page" not in r.text


def test_who_has_no_right_is_refused_not_asked(
    coach_client: TestClient, db: Session, seed: Seed
) -> None:
    _stale(db, seed.coach)
    for url in ("/api/v1/admin/permissions", "/api/v1/admin/admin-rights"):
        r = coach_client.put(url, json={})
        assert r.status_code == 403 and "confirmation" not in r.text
    with TestClient(coach_client.app) as guest:
        assert guest.get("/api/v1/auth/confirm").status_code == 401
        body = {"secret": COACH_PASSWORD}
        assert guest.post("/api/v1/auth/confirm", json=body).status_code in (401, 403)


def test_signing_in_counts_as_confirming_but_not_the_first_step(
    app: FastAPI, admin_client: TestClient, db: Session, seed: Seed
) -> None:
    secret, _codes = _set_up(admin_client)
    with TestClient(app) as c:
        assert _password_step(c, "admin", ADMIN_PASSWORD).startswith("/login/2fa")
        waiting = AuthService(db, app.state.settings).resolve(c.cookies.get("scm_session"))
        assert waiting is not None and waiting.session.confirmed_at is None
        assert c.post("/api/v1/auth/confirm", json={"secret": ADMIN_PASSWORD}).status_code != 200
        data = {"code": _code(secret, 1), "csrf_token": page_csrf(c, "/login/2fa"), "next": "/"}
        assert c.post("/login/2fa", data=data, follow_redirects=False).status_code == 303
        assert c.get("/api/v1/auth/confirm").json()["confirmed"] is True
