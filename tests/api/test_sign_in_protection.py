"""The protection of the sign-in: two-step sign-in for administrators with days to set it
up, the notice about a new device with «Це не я», and confirming again before what matters.
Written from the side that must be refused, and for nobody being locked out."""

from __future__ import annotations

import re
import shutil
from collections.abc import Callable, Iterator
from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime, timedelta
from pathlib import Path
from time import monotonic, sleep, time
from typing import Any, cast

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import delete, func, select, update
from sqlalchemy import text as sql
from sqlalchemy.orm import Session

from app.core.auth import devices, page_notices, second_step, sign_in_changes, totp
from app.core.auth import reset as reset_module
from app.core.auth.confirm import CONFIRM_FIELD
from app.core.auth.devices import DEVICE_COOKIE
from app.core.auth.passwords import hash_password
from app.core.auth.second_step import GRACE_DAYS
from app.core.auth.service import AuthService, hash_token
from app.core.auth.twofactor import TwoFactorService
from app.core.config import Settings
from app.core.context import Actor
from app.core.db import begin_write, get_db, utcnow
from app.core.i18n import get_translator
from app.core.models import (
    AuditLog,
    InstallationMark,
    KnownDevice,
    LoginAttempt,
    PasswordReset,
    RecoveryCode,
    Role,
    SignInChange,
    User,
    UserPref,
    UserSession,
)
from app.core.options import STAFF_SECOND_STEP, ClubOptions
from app.modules.notifications import delivery
from app.modules.notifications.channels import TelegramChannel
from app.modules.notifications.models import Delivery, NotificationPref
from app.modules.notifications.outgoing import TEST_OUTBOX
from app.modules.notifications.reset_channel import TEST_TELEGRAM_OUTBOX
from app.modules.notifications.settings import get_notify_settings
from app.modules.notifications.telegram import TelegramUpdate
from app.modules.telegram_hub.models import TgConversation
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


def _back_in(c: TestClient, db: Session, seed: Seed, secret: str) -> None:
    """Switching two-step sign-in on ended the other sessions: the same browser signs in
    again, now with a code."""
    for _ in range(2):  # a code works once: the one of this moment is free before and after
        db.rollback()
        coach = db.get(User, seed.coach.id)
        assert coach is not None
        coach.totp_last_step = None
        db.commit()
        me = c.get("/api/v1/auth/me")
        if me.status_code == 200:
            c.headers["X-CSRF-Token"] = me.json()["csrf_token"]
            return
        body = {"username": "coach", "password": COACH_PASSWORD}
        assert c.post("/api/v1/auth/login", json=body).json()["two_factor_required"]
        r = c.post("/api/v1/auth/2fa/verify", json={"code": _code(secret)})
        assert r.status_code == 204, r.text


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
    # Whoever finds the session open must show who they are first; no circle of redirects.
    _stale(db, seed.admin)
    r = admin_client.get("/account/2fa", follow_redirects=False)
    assert r.headers["location"] == "/account/confirm?next=%2Faccount%2F2fa"
    assert "data-confirm-again-page" in admin_client.get(r.headers["location"]).text
    assert admin_client.get("/api/v1/auth/confirm").json()["confirmed"] is False
    page = admin_client.post(
        "/account/confirm", data={"secret": ADMIN_PASSWORD, "next": "/account/2fa"}
    ).text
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
    # "Not now" is for some weeks, not for good.
    pref = db.scalars(select(UserPref).where(UserPref.key == second_step.PREF)).one()
    asked = date.fromisoformat(str(pref.value).removeprefix("invite:"))
    for days, shown in ((27, False), (28, True)):
        pref.value = f"invite:{(asked - timedelta(days=days)).isoformat()}"
        db.commit()
        assert ('data-second-step="invite"' in coach_client.get("/").text) is shown

    _ask_staff(db, seed)
    status = coach_client.get("/api/v1/auth/2fa").json()
    assert status["required"] is True and status["due_at"]
    assert 'data-second-step="due"' in coach_client.get("/account/password").text

    db.execute(
        sql("UPDATE club_option SET updated_at = '2020-01-01 00:00:00' WHERE key = :key"),
        {"key": STAFF_SECOND_STEP},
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


def test_an_open_session_cannot_set_two_step_sign_in_up_by_itself(
    admin_client: TestClient, db: Session, seed: Seed
) -> None:
    """Otherwise its own new code would confirm everything else."""
    _stale(db, seed.admin)
    for path in ("setup", "confirm"):
        r = admin_client.post(f"/api/v1/auth/2fa/{path}", json={"code": "123456"})
        assert (r.status_code, r.json()["detail"]) == (403, "confirmation_required")
        r = admin_client.post(f"/account/2fa/{path}", data={"code": "123456"})
        assert r.status_code == 403 and "data-confirm-again-page" in r.text
        assert "data-qr" not in r.text
    db.refresh(seed.admin)
    assert seed.admin.totp_secret is None
    page = admin_client.get("/account/2fa").text
    assert re.search(r'action="/account/2fa/setup"[^>]* data-confirm-again', page)


def test_a_new_phone_needs_the_password_and_a_code_and_the_old_one_works_meanwhile(
    app: FastAPI, admin_client: TestClient, db: Session, seed: Seed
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
    new = r.json()["secret"]
    # A wrong code changes nothing, and whoever stops here goes on with the old phone.
    bad = admin_client.post("/account/2fa/confirm", data={"code": "000000"})
    assert bad.status_code == 400 and "data-2fa-next" in bad.text and new in bad.text
    db.refresh(seed.admin)
    assert new not in (seed.admin.totp_next_secret or new)  # encrypted
    with TestClient(app) as c:
        assert _password_step(c, "admin", ADMIN_PASSWORD).startswith("/login/2fa")
        token = page_csrf(c, "/login/2fa")
        for code, status in ((_code(new), 400), (_code(secret, 1), 303)):
            data = {"code": code, "csrf_token": token, "next": "/"}
            r = c.post("/login/2fa", data=data, follow_redirects=False)
            assert r.status_code == status
    r = admin_client.post("/api/v1/auth/2fa/confirm", json={"code": _code(new)})
    assert r.status_code == 200 and not set(r.json()["recovery_codes"]) & set(codes)
    assert _actions(db, "2fa_replaced") == 1
    db.refresh(seed.admin)
    assert seed.admin.totp_next_secret is None
    r = admin_client.post("/api/v1/auth/2fa/confirm", json={"code": _code(new, 1)})
    assert r.json()["code"] == "auth.2fa.already_enabled"


@pytest.mark.parametrize(
    ("steps", "key", "minutes"),
    [
        (10, "auth.2fa.clock_behind", "5"),
        (-10, "auth.2fa.clock_ahead", "5"),
        (241, "auth.2fa.clock_behind", "120"),
        (400, "auth.2fa.code_invalid", None),
    ],
)
def test_a_wrong_clock_is_named_and_the_code_is_not_accepted(
    admin_client: TestClient, steps: int, key: str, minutes: str | None
) -> None:
    secret = admin_client.post("/api/v1/auth/2fa/setup", json={}).json()["secret"]
    r = admin_client.post("/api/v1/auth/2fa/confirm", json={"code": _code(secret, steps)})
    assert r.status_code == 400 and r.json()["code"] == key
    if minutes:
        assert minutes in r.json()["detail"]
        page = admin_client.post("/account/2fa/confirm", data={"code": _code(secret, steps)})
        assert page.status_code == 400 and f" {minutes} " in page.text
    assert admin_client.get("/api/v1/auth/2fa").json()["enabled"] is False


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
            answer = devices.raise_alarm(own, settings, token, "")
            return answer.sent if answer else None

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
    body = {"current_password": COACH_PASSWORD, "new_password": "Sunflower-Kettle-58"}
    assert stranger.post(url.replace("/mine", "/not-mine"), json=body).status_code == 404
    assert admin_client.post(url.replace("/mine", "/not-mine"), json=body).status_code == 404
    assert admin_client.post(url).status_code == 404
    assert len(coach_client.get("/api/v1/auth/devices/new").json()) == 1
    assert coach_client.post(url).status_code == 204
    assert "data-new-device" not in coach_client.get("/").text
    assert coach_client.post(url).status_code == 404


def test_not_mine_in_the_program_does_everything_in_one_step(
    app: FastAPI, coach_client: TestClient, stranger: TestClient, mailbox: list[Any]
) -> None:
    path = _alarm(mailbox)
    device = coach_client.get("/api/v1/auth/devices/new").json()[0]["id"]
    url = f"/account/devices/{device}/not-mine"
    new = "Sunflower-Kettle-58"
    data = {"current_password": COACH_PASSWORD, "new_password": new, "confirm_password": new}
    # Nothing happens until everything is right.
    assert "data-not-mine" in coach_client.get(url).text
    for wrong in (
        {"current_password": "Wrong-Horse-77"},
        {"confirm_password": "Another-Kettle-58"},
        {"new_password": "short", "confirm_password": "short"},
        {"new_password": COACH_PASSWORD, "confirm_password": COACH_PASSWORD},
    ):
        r = coach_client.post(url, data={**data, **wrong})
        assert r.status_code == 400 and "data-not-mine" in r.text
        assert new not in r.text
    assert stranger.get(url, follow_redirects=False).headers["location"] == "/account/password"
    assert stranger.get("/api/v1/auth/me").status_code == 200

    r = coach_client.post(url, data=data, follow_redirects=False)
    assert r.status_code == 303 and r.headers["location"] == "/"
    assert stranger.get("/api/v1/auth/me").status_code == 401
    assert coach_client.get("/", follow_redirects=False).status_code == 200
    assert coach_client.get(path).status_code == 404
    with TestClient(app) as c:  # the old password does not work for a moment longer
        body = {"username": "coach", "password": COACH_PASSWORD}
        assert c.post("/api/v1/auth/login", json=body).status_code == 400
        assert (
            c.post("/api/v1/auth/login", json={"username": "coach", "password": new}).status_code
            == 200
        )


def _press(app: FastAPI, path: str) -> None:
    with TestClient(app) as guest:
        r = guest.post(path, data={"csrf_token": page_csrf(guest, path)})
        assert 'data-sign-in-alarm="sent"' in r.text


def _coach(db: Session, seed: Seed) -> User:
    db.rollback()
    db.refresh(seed.coach)
    return seed.coach


def _change_email(c: TestClient, email: str) -> None:
    body = {"email": email, "current_password": COACH_PASSWORD}
    r = c.put("/api/v1/auth/email", json=body)
    assert r.status_code == 200, r.text


def _told(mailbox: list[Any]) -> set[tuple[str, bool]]:
    """Who got a letter, and whether it had a link."""
    return {(m[0], PUBLIC in m[2]) for m in mailbox}


NEW_PASSWORD = "Sunflower-Kettle-58"


def _devices(c: TestClient) -> list[str]:
    return [d["id"] for d in c.get("/api/v1/auth/devices/new").json()]


def _answer(c: TestClient, device: str, now: str = COACH_PASSWORD) -> Any:
    new = NEW_PASSWORD if now == COACH_PASSWORD else "Autumn-Ladder-93"
    body = {"current_password": now, "new_password": new}
    return c.post(f"/api/v1/auth/devices/{device}/not-mine", json=body)


def _age(db: Session, days: int) -> None:
    """The devices and the changes happened this much earlier."""
    db.rollback()
    for model, names in (
        (KnownDevice, ("created_at", "noticed_at", "alarm_expires_at", "last_seen_at")),
        (SignInChange, ("created_at",)),
    ):
        for row in db.scalars(select(model)):  # type: ignore[var-annotated]
            for name in names:
                if (at := getattr(row, name)) is not None:
                    setattr(row, name, at - timedelta(days=days))
    db.commit()


def test_every_change_of_the_address_is_told_to_both(
    coach_client: TestClient, mailbox: list[Any]
) -> None:
    _change_email(coach_client, "new@example.com")
    assert _told(mailbox) == {("coach@example.com", False), ("new@example.com", False)}


def test_the_address_a_stranger_set_does_not_get_the_link(
    app: FastAPI, stranger: TestClient, mailbox: list[Any], db: Session, seed: Seed
) -> None:
    path = _alarm(mailbox)
    _change_email(stranger, "other@example.net")
    _change_email(stranger, "third@example.net")
    mailbox.clear()
    _press(app, path)
    assert _coach(db, seed).email == "coach@example.com"
    # Told to both; only the address that stands gets the link.
    assert _told(mailbox) == {
        ("coach@example.com", True),
        ("coach@example.com", False),
        ("third@example.net", False),
    }
    assert _actions(db, "sign_in_restored") == 1


def test_a_second_browser_of_the_stranger_does_not_keep_the_address(
    app: FastAPI,
    coach_client: TestClient,
    stranger: TestClient,
    mailbox: list[Any],
    db: Session,
    seed: Seed,
) -> None:
    path = _alarm(mailbox)
    with TestClient(app) as again:
        web_login(again, "coach", COACH_PASSWORD)
        _change_email(again, "other@example.net")
        _press(app, path)
        assert again.get("/api/v1/auth/me").status_code == 401
    assert _coach(db, seed).email == "coach@example.com"


def test_the_link_of_a_letter_never_touches_the_second_step(
    app: FastAPI,
    coach_client: TestClient,
    stranger: TestClient,
    mailbox: list[Any],
    db: Session,
    seed: Seed,
) -> None:
    """The letter lies in a former mailbox and somebody else reads it: the "stranger" is
    the owner's own new phone here."""
    path = _alarm(mailbox)
    _change_email(stranger, "new@example.com")
    _secret, codes = _set_up(stranger)
    key = _coach(db, seed).totp_secret
    mailbox.clear()
    with TestClient(app) as guest:
        page = guest.get(path).text
        r = guest.post(path, data={"csrf_token": page_csrf(guest, path)})
    for text in (page, r.text):
        assert "data-second-step-stays" in text and "адміністратора клубу" in text
    coach = _coach(db, seed)
    assert coach.totp_enabled and coach.totp_secret == key
    assert db.scalar(select(func.count()).where(RecoveryCode.user_id == coach.id)) == len(codes)
    assert ("new@example.com", False) in _told(mailbox)
    # The password alone opens nothing.
    link = next(m for letter in mailbox if (m := RESET_RE.search(_text(letter))))
    with TestClient(app) as c:
        token = link.group(0).rsplit("/", 1)[1]
        body = {"token": token, "new_password": NEW_PASSWORD}
        assert c.post("/api/v1/auth/password/reset", json=body).status_code == 204
        assert _password_step(c, "coach", NEW_PASSWORD).startswith("/login/2fa")


def test_after_the_link_a_known_device_can_still_take_the_codes_of_a_stranger_away(
    app: FastAPI, coach_client: TestClient, mailbox: list[Any], db: Session, seed: Seed
) -> None:
    secret, codes = _set_up(coach_client)
    with TestClient(app) as c:
        _password_step(c, "coach", COACH_PASSWORD)
        data = {"code": codes[0], "csrf_token": page_csrf(c, "/login/2fa"), "next": "/"}
        assert c.post("/login/2fa", data=data, follow_redirects=False).status_code == 303
        c.headers["X-CSRF-Token"] = c.get("/api/v1/auth/me").json()["csrf_token"]
        r = c.post("/api/v1/auth/2fa/recovery-codes", json={"code": _code(secret, 1)})
        assert r.status_code == 200, r.text
    _press(app, _alarm(mailbox))
    link = next(m for letter in mailbox if (m := RESET_RE.search(_text(letter))))
    coach = _coach(db, seed)
    coach.totp_last_step = None
    db.commit()
    with TestClient(app, cookies={DEVICE_COOKIE: coach_client.cookies[DEVICE_COOKIE]}) as own:
        body = {"token": link.group(0).rsplit("/", 1)[1], "new_password": NEW_PASSWORD}
        assert own.post("/api/v1/auth/password/reset", json=body).status_code == 204
        _password_step(own, "coach", NEW_PASSWORD)
        data = {"code": _code(secret), "csrf_token": page_csrf(own, "/login/2fa"), "next": "/"}
        assert own.post("/login/2fa", data=data, follow_redirects=False).status_code == 303
        own.headers["X-CSRF-Token"] = own.get("/api/v1/auth/me").json()["csrf_token"]
        (device,) = _devices(own)
        assert _answer(own, device, NEW_PASSWORD).json()["second_step_kept"] is False
        assert _devices(own) == []
    coach = _coach(db, seed)
    assert coach.totp_enabled
    assert db.scalar(select(func.count()).where(RecoveryCode.user_id == coach.id)) == 0


def test_an_answer_in_the_program_takes_the_second_step_of_a_stranger_away(
    coach_client: TestClient, stranger: TestClient, db: Session, seed: Seed
) -> None:
    _set_up(stranger)
    (device,) = _devices(coach_client)
    page = coach_client.get(f"/account/devices/{device}/not-mine").text
    assert "резервні коди перестануть діяти" in page and "data-second-step-stays" not in page
    r = _answer(coach_client, device)
    assert r.json() == {"channels_lost": [], "second_step_kept": False, "still_waiting": []}
    coach = _coach(db, seed)
    assert (coach.totp_enabled, coach.totp_secret, coach.totp_next_secret) == (False, None, None)
    assert db.scalar(select(func.count()).where(RecoveryCode.user_id == coach.id)) == 0


def test_a_later_device_whose_link_is_over_does_not_keep_its_second_step(
    app: FastAPI, coach_client: TestClient, stranger: TestClient, db: Session, seed: Seed
) -> None:
    with TestClient(app) as second:
        web_login(second, "coach", COACH_PASSWORD)
        _set_up(second)
    _age(db, 9)
    first = _devices(coach_client)[-1]
    assert _answer(coach_client, first).json()["second_step_kept"] is False
    assert _coach(db, seed).totp_enabled is False


def test_a_later_device_with_its_own_link_stands_until_it_is_answered(
    app: FastAPI, coach_client: TestClient, stranger: TestClient, db: Session, seed: Seed
) -> None:
    with TestClient(app) as second:
        web_login(second, "coach", COACH_PASSWORD)
        _set_up(second)
    later, first = _devices(coach_client)
    assert _answer(coach_client, first).json()["second_step_kept"] is True
    assert _coach(db, seed).totp_enabled and _devices(coach_client) == [later]
    r = _answer(coach_client, later, NEW_PASSWORD)
    assert r.status_code == 200 and _coach(db, seed).totp_enabled is False


def test_changes_older_than_thirty_days_are_left_and_dropped_daily(
    coach_client: TestClient, stranger: TestClient, db: Session, seed: Seed
) -> None:
    _set_up(stranger)
    device = _devices(coach_client)[0]
    old = utcnow() - timedelta(days=31)
    db.execute(update(SignInChange).values(created_at=old))
    db.commit()
    _answer(coach_client, device)
    assert _coach(db, seed).totp_enabled
    sign_in_changes.drop_old(db)
    assert db.scalar(select(func.count()).select_from(SignInChange)) == 0


def test_a_device_nobody_answered_about_may_never_answer_itself(
    app: FastAPI, coach_client: TestClient, stranger: TestClient, db: Session, seed: Seed
) -> None:
    _age(db, 31)
    with TestClient(app) as phone:
        web_login(phone, "coach", COACH_PASSWORD)
        secret, _codes = _set_up(phone)
        # The other new device was signed out by that; it signs in again.
        assert stranger.get("/api/v1/auth/me").status_code == 401
        _back_in(stranger, db, seed, secret)
        assert _devices(stranger) == []
        device = db.scalars(
            select(KnownDevice.id)
            .where(KnownDevice.user_id == seed.coach.id)
            .order_by(KnownDevice.created_at.desc())
        ).first()
        assert device and _answer(stranger, device).status_code == 404
        assert phone.get("/api/v1/auth/me").status_code == 200
    assert _coach(db, seed).totp_enabled


def test_a_session_whose_device_was_forgotten_answers_nothing(
    app: FastAPI, coach_client: TestClient, stranger: TestClient, db: Session, seed: Seed
) -> None:
    """Many sign-ins push the oldest device out; its session is no older one for that."""
    db.rollback()
    db.execute(delete(KnownDevice).where(KnownDevice.noticed_at.is_not(None)))
    db.commit()
    with TestClient(app) as phone:
        web_login(phone, "coach", COACH_PASSWORD)
        _set_up(phone)
        (device,) = _devices(coach_client)
        assert _devices(stranger) == []
        assert _answer(stranger, device).status_code == 404
    assert _coach(db, seed).totp_enabled


def test_an_address_the_administrator_sets_is_told_to_both(
    admin_client: TestClient, mailbox: list[Any], db: Session, seed: Seed
) -> None:
    url = f"/api/v1/admin/users/{seed.coach.id}"
    for email, told in (
        (None, {"coach@example.com"}),
        ("first@example.com", {"first@example.com"}),
        ("second@example.com", {"first@example.com", "second@example.com"}),
        ("second@example.com", set()),
    ):
        mailbox.clear()
        body = {"display_name": seed.coach.display_name, "is_active": True, "email": email}
        r = admin_client.patch(url, json=body)
        assert r.status_code == 200, r.text
        assert _told(mailbox) == {(to, False) for to in told}


def test_a_session_from_before_the_upgrade_does_not_touch_the_second_step(
    app: FastAPI,
    coach_client: TestClient,
    stranger: TestClient,
    db: Session,
    seed: Seed,
) -> None:
    db.rollback()
    row = db.scalars(select(KnownDevice).where(KnownDevice.noticed_at.is_not(None))).one()
    db.execute(update(UserSession).where(UserSession.device_id == row.id).values(device_id=None))
    db.delete(row)
    db.commit()
    with TestClient(app) as phone:
        web_login(phone, "coach", COACH_PASSWORD)
        _set_up(phone)
        (device,) = _devices(stranger)
        page = stranger.get(f"/account/devices/{device}/not-mine").text
        assert "data-second-step-stays" in page and "резервні коди перестануть діяти" not in page
        assert _answer(stranger, device).json()["second_step_kept"] is True
        assert phone.get("/api/v1/auth/me").status_code == 401
    assert _coach(db, seed).totp_enabled


def test_an_account_whose_sign_in_was_renewed_gets_nothing_old_back(
    app: FastAPI,
    stranger: TestClient,
    mailbox: list[Any],
    db: Session,
    seed: Seed,
    settings: Settings,
) -> None:
    path = _alarm(mailbox)
    _change_email(stranger, "new@example.com")
    AuthService(db, settings).renew_sign_in(_coach(db, seed))
    db.commit()
    with TestClient(app) as guest:
        assert guest.get(path).status_code == 404
        assert guest.post(path, data={"csrf_token": page_csrf(guest)}).status_code == 404
    assert _coach(db, seed).email == "new@example.com"
    assert db.scalar(select(func.count()).select_from(SignInChange)) == 0


@pytest.mark.parametrize("by", ["link", "program"])
def test_two_step_sign_in_a_stranger_moved_goes_back_only_by_an_answer_in_the_program(
    app: FastAPI, coach_client: TestClient, mailbox: list[Any], db: Session, seed: Seed, by: str
) -> None:
    _secret, codes = _set_up(coach_client)
    key = _coach(db, seed).totp_secret
    with TestClient(app) as c:
        assert _password_step(c, "coach", COACH_PASSWORD).startswith("/login/2fa")
        data = {"code": codes[0], "csrf_token": page_csrf(c, "/login/2fa"), "next": "/"}
        assert c.post("/login/2fa", data=data, follow_redirects=False).status_code == 303
        c.headers["X-CSRF-Token"] = c.get("/api/v1/auth/me").json()["csrf_token"]
        body = {"password": COACH_PASSWORD, "code": codes[1]}
        r = c.post("/api/v1/auth/2fa/replace", json=body)
        r = c.post("/api/v1/auth/2fa/confirm", json={"code": _code(r.json()["secret"])})
        assert r.status_code == 200
        body = {"password": COACH_PASSWORD, "code": r.json()["recovery_codes"][0]}
        assert c.post("/api/v1/auth/2fa/disable", json=body).status_code in (200, 204)
    assert _coach(db, seed).totp_enabled is False
    if by == "link":
        _press(app, _alarm(mailbox))
        assert _coach(db, seed).totp_enabled is False
        return
    assert _answer(coach_client, _devices(coach_client)[0]).status_code == 200
    coach = _coach(db, seed)
    assert coach.totp_enabled and coach.totp_secret == key
    assert db.scalar(select(func.count()).where(RecoveryCode.user_id == coach.id)) == 0


def test_an_old_link_does_not_undo_what_the_owner_did_later(
    app: FastAPI,
    coach_client: TestClient,
    stranger: TestClient,
    mailbox: list[Any],
    db: Session,
    seed: Seed,
) -> None:
    """Whoever holds the letter can end the sessions, not take the protection away."""
    path = _alarm(mailbox)
    _change_email(stranger, "other@example.net")
    _change_email(coach_client, "new@example.com")
    _set_up(coach_client)
    key = _coach(db, seed).totp_secret
    _press(app, path)
    coach = _coach(db, seed)
    assert coach.email == "new@example.com"
    assert coach.totp_enabled and coach.totp_secret == key
    assert db.scalar(select(func.count()).where(RecoveryCode.user_id == coach.id)) == 10


LINK = "/api/v1/notifications/telegram/link"
OLD_CHAT, NEW_CHAT = "700100201", "700100202"


class _Silent:
    def send_plain(self, *_a: Any, **_kw: Any) -> bool:
        return True


def _start(db: Session, chat: str, code: str) -> None:
    """The code is sent to the bot from this chat."""
    db.rollback()
    raw = {"message": {"chat": {"id": int(chat), "type": "private"}, "text": f"/start {code}"}}
    now = utcnow()
    delivery.NOTIFICATIONS_HANDLER.handle(
        TelegramUpdate(db, raw, cast(TelegramChannel, _Silent()), now, get_translator("uk"))
    )


def _link(db: Session, c: TestClient, chat: str) -> None:
    r = c.post(LINK, json={"current_password": COACH_PASSWORD})
    assert r.status_code == 200, r.text
    _start(db, chat, r.json()["code"])


def _chat(db: Session, user: User) -> str | None:
    db.rollback()
    return db.scalar(
        select(NotificationPref.telegram_chat_id).where(NotificationPref.user_id == user.id)
    )


@pytest.fixture
def bot(monkeypatch: pytest.MonkeyPatch, settings: Settings) -> Iterator[None]:
    monkeypatch.setenv("SCM_NOTIFY_TELEGRAM_BOT_TOKEN", "123:test-token")
    monkeypatch.setattr("app.core.config.get_settings", lambda: settings)
    get_notify_settings.cache_clear()
    TEST_TELEGRAM_OUTBOX.clear()
    yield
    TEST_TELEGRAM_OUTBOX.clear()


def test_a_chat_linked_by_a_stranger_does_not_get_the_link(
    app: FastAPI,
    bot: None,
    coach_client: TestClient,
    stranger: TestClient,
    mailbox: list[Any],
    db: Session,
    seed: Seed,
) -> None:
    path = _alarm(mailbox)
    _link(db, stranger, NEW_CHAT)
    assert stranger.post(LINK, json={"current_password": COACH_PASSWORD}).status_code == 200
    assert _chat(db, seed.coach) == NEW_CHAT
    _press(app, path)
    pref = db.scalars(
        select(NotificationPref).where(NotificationPref.user_id == seed.coach.id)
    ).one()
    db.refresh(pref)
    assert (pref.telegram_chat_id, pref.link_code) == (None, None)
    assert "telegram" not in pref.channels
    assert NEW_CHAT not in [chat for chat, _text_ in TEST_TELEGRAM_OUTBOX]


@pytest.mark.parametrize("how", ["replaced", "removed", "removed_and_replaced"])
def test_the_earlier_chat_comes_back_and_gets_the_link(
    app: FastAPI,
    bot: None,
    coach_client: TestClient,
    stranger: TestClient,
    mailbox: list[Any],
    db: Session,
    seed: Seed,
    how: str,
    caplog: pytest.LogCaptureFixture,
) -> None:
    caplog.set_level("DEBUG")
    path = _alarm(mailbox)
    _link(db, coach_client, OLD_CHAT)
    if how != "replaced":
        assert stranger.delete(LINK).status_code == 200
        assert _chat(db, seed.coach) is None
    if how != "removed":
        _link(db, stranger, NEW_CHAT)
        assert _chat(db, seed.coach) == NEW_CHAT
    TEST_TELEGRAM_OUTBOX.clear()
    with TestClient(app) as guest:
        r = guest.post(path, data={"csrf_token": page_csrf(guest, path)})
    assert 'data-sign-in-alarm="sent"' in r.text and "data-chat-lost" not in r.text
    assert _chat(db, seed.coach) == OLD_CHAT
    assert [chat for chat, text in TEST_TELEGRAM_OUTBOX if RESET_RE.search(text)] == [OLD_CHAT]
    # Neither chat is written anywhere it can be read.
    rows = db.scalars(select(AuditLog)).all()
    told = " ".join(f"{r.summary} {r.changes}" for r in rows) + caplog.text + r.text
    assert "telegram" in told
    assert OLD_CHAT not in told and NEW_CHAT not in told


@pytest.mark.parametrize("why", ["blocked", "refused"])
@pytest.mark.parametrize("by", ["link", "page", "api"])
def test_an_earlier_chat_that_cannot_be_used_stays_out_and_the_page_says_so(
    app: FastAPI,
    bot: None,
    coach_client: TestClient,
    stranger: TestClient,
    mailbox: list[Any],
    db: Session,
    seed: Seed,
    why: str,
    by: str,
) -> None:
    path = _alarm(mailbox)
    _link(db, coach_client, OLD_CHAT)
    _link(db, stranger, NEW_CHAT)
    if why == "blocked":
        db.add(TgConversation(club_id=seed.club.id, chat_id=OLD_CHAT, blocked=True))
    else:
        db.add(
            Delivery(
                club_id=seed.club.id,
                kind="x",
                channel="telegram",
                recipient=OLD_CHAT,
                title="x",
                dedup_key="x",
                status="failed",
                last_error="Telegram 403: Forbidden: bot was blocked by the user",
            )
        )
    db.commit()
    new = "Sunflower-Kettle-58"
    if by == "link":
        with TestClient(app) as guest:
            r = guest.post(path, data={"csrf_token": page_csrf(guest, path)})
        assert 'data-sign-in-alarm="sent"' in r.text and "data-chat-lost" in r.text
        assert "повернути не вдалося" in r.text
    else:
        device = coach_client.get("/api/v1/auth/devices/new").json()[0]["id"]
        if by == "page":
            data = {"current_password": COACH_PASSWORD}
            data |= {"new_password": new, "confirm_password": new}
            r = coach_client.post(f"/account/devices/{device}/not-mine", data=data)
            assert r.status_code == 200 and "повернути не вдалося" in r.text
        else:
            body = {"current_password": COACH_PASSWORD, "new_password": new}
            r = coach_client.post(f"/api/v1/auth/devices/{device}/not-mine", json=body)
            assert r.status_code == 200 and r.json()["channels_lost"] == ["telegram"]
    assert OLD_CHAT not in r.text and NEW_CHAT not in r.text
    assert _chat(db, seed.coach) is None
    assert not [t for chat, t in TEST_TELEGRAM_OUTBOX if chat in (OLD_CHAT, NEW_CHAT)]


def test_an_earlier_chat_of_several_accounts_of_one_person_comes_back(
    app: FastAPI,
    bot: None,
    coach_client: TestClient,
    stranger: TestClient,
    mailbox: list[Any],
    db: Session,
    seed: Seed,
) -> None:
    path = _alarm(mailbox)
    _link(db, coach_client, OLD_CHAT)
    _link(db, stranger, NEW_CHAT)
    db.add(NotificationPref(user_id=seed.admin.id, telegram_chat_id=OLD_CHAT))
    db.commit()
    _press(app, path)
    assert _chat(db, seed.coach) == _chat(db, seed.admin) == OLD_CHAT


def test_a_chat_the_owner_linked_afterwards_stays(
    app: FastAPI,
    bot: None,
    coach_client: TestClient,
    stranger: TestClient,
    mailbox: list[Any],
    db: Session,
    seed: Seed,
) -> None:
    path = _alarm(mailbox)
    _link(db, coach_client, OLD_CHAT)
    _link(db, stranger, NEW_CHAT)
    _link(db, coach_client, "700100203")
    _press(app, path)
    assert _chat(db, seed.coach) == "700100203"


def test_a_code_the_owner_did_not_use_keeps_nothing_of_the_stranger(
    app: FastAPI,
    bot: None,
    coach_client: TestClient,
    stranger: TestClient,
    mailbox: list[Any],
    db: Session,
    seed: Seed,
) -> None:
    path = _alarm(mailbox)
    _link(db, coach_client, OLD_CHAT)
    _link(db, stranger, NEW_CHAT)
    r = coach_client.post(LINK, json={"current_password": COACH_PASSWORD})
    assert r.status_code == 200
    _press(app, path)
    assert _chat(db, seed.coach) == OLD_CHAT


# ---- the limit of tries, for requests at the same moment ---------------------------------


@pytest.fixture
def slow_count(monkeypatch: pytest.MonkeyPatch) -> None:
    """A try is counted a moment later, so a gap before it would be seen."""
    real = AuthService.begin_try

    def late(self: AuthService, *a: Any, **kw: Any) -> Any:
        sleep(0.1)
        return real(self, *a, **kw)

    monkeypatch.setattr(AuthService, "begin_try", late)


def _at_once(send: Callable[[], Any], limit: int) -> None:
    """More requests than the limit, all at once: no more tries than the limit."""
    with ThreadPoolExecutor(limit + 4) as pool:
        answers = [f.result() for f in [pool.submit(send) for _ in range(limit + 4)]]
    assert {r.status_code for r in answers} == {400}, [r.text for r in answers]
    refused = [r for r in answers if "auth.login.locked" in r.text]
    assert len(answers) - len(refused) == limit, [r.text for r in answers]


@pytest.mark.parametrize(
    "route", ["confirm", "password", "email", "telegram", "not-mine", "disable", "replace", "codes"]
)
def test_requests_at_once_get_no_more_tries_than_the_limit(
    slow_count: None,
    bot: None,
    coach_client: TestClient,
    stranger: TestClient,
    db: Session,
    settings: Settings,
    route: str,
) -> None:
    wrong, new = "Wrong-Horse-77", "Sunflower-Kettle-58"
    auth = "/api/v1/auth"
    method, body = "POST", {"current_password": wrong}
    url = {"confirm": f"{auth}/confirm", "password": f"{auth}/password"}.get(route, "")
    if route == "confirm":
        body = {"secret": wrong}
    elif route == "password":
        body["new_password"] = new
    elif route == "email":
        method, url = "PUT", f"{auth}/email"
        body["email"] = "coach2@example.com"
    elif route == "telegram":
        url = LINK
    elif route == "not-mine":
        device = coach_client.get(f"{auth}/devices/new").json()[0]["id"]
        url = f"{auth}/devices/{device}/not-mine"
        body["new_password"] = new
    else:
        _set_up(coach_client)
        url = f"{auth}/2fa/" + ("recovery-codes" if route == "codes" else route)
        body = {"code": "wrong-code"}
        if route != "codes":
            body["password"] = COACH_PASSWORD
    _at_once(lambda: coach_client.request(method, url, json=body), settings.login_max_attempts)
    assert _actions(db, "confirm_failed") == settings.login_max_attempts


def test_sign_ins_at_once_get_no_more_tries_than_the_limit(
    slow_count: None, app: FastAPI, coach_client: TestClient, db: Session, settings: Settings
) -> None:
    _set_up(coach_client)
    limit = settings.login_max_attempts
    with TestClient(app) as c:
        right = {"username": "coach", "password": COACH_PASSWORD}
        assert c.post("/api/v1/auth/login", json=right).status_code == 200
        _at_once(lambda: c.post("/api/v1/auth/2fa/verify", json={"code": "wrong-code"}), limit)
        db.execute(delete(LoginAttempt))
        db.commit()
        wrong = {"username": "coach", "password": "Wrong-Horse-77"}
        _at_once(lambda: c.post("/api/v1/auth/login", json=wrong), limit)
        assert db.scalar(select(func.count()).select_from(LoginAttempt)) == limit


def test_right_answers_leave_no_trace_in_the_count(
    coach_client: TestClient, db: Session, seed: Seed, settings: Settings
) -> None:
    url = "/api/v1/auth/confirm"
    for _ in range(settings.login_max_attempts - 1):
        assert coach_client.post(url, json={"secret": "Wrong-Horse-77"}).status_code == 400
    for _ in range(3):
        assert coach_client.post(url, json={"secret": COACH_PASSWORD}).status_code == 200
    db.rollback()
    counts = db.scalars(
        select(UserSession.failed_confirms).where(UserSession.user_id == seed.coach.id)
    )
    assert counts.all() == [settings.login_max_attempts - 1]
    assert coach_client.post(url, json={"secret": "Wrong-Horse-77"}).status_code == 400
    r = coach_client.post(url, json={"secret": COACH_PASSWORD})
    assert r.status_code == 400 and "auth.login.locked" in r.text


@pytest.mark.parametrize("secret", ["aaaaabbbbb", "Wrong-Horse-77"])
def test_nobody_waits_while_the_hashes_are_compared(
    coach_client: TestClient, db: Session, seed: Seed, monkeypatch: pytest.MonkeyPatch, secret: str
) -> None:
    _set_up(coach_client)
    compared, waits = [], []

    def slow(_hash: str | None, _text: str) -> bool:
        compared.append(1)
        started = monotonic()
        with get_db().session() as other:  # a second writer, in the middle of the check
            begin_write(other)
            other.rollback()
        waits.append(monotonic() - started)
        return False

    monkeypatch.setattr("app.core.auth.confirm.verify_password", slow)
    monkeypatch.setattr("app.core.auth.totp.verify_password", slow)
    r = coach_client.post("/api/v1/auth/confirm", json={"secret": secret})
    assert r.status_code == 400
    # The recovery codes are looked through only for a text of their form.
    assert len(compared) == (11 if secret == "aaaaabbbbb" else 1)
    assert max(waits) < 2


def test_nobody_waits_for_the_codes_of_a_sign_in(
    app: FastAPI, coach_client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    _set_up(coach_client)
    compared = []

    def free(_hash: str | None, _text: str) -> bool:
        with get_db().session() as other:
            begin_write(other)
            other.rollback()
        compared.append(1)
        return False

    with TestClient(app) as c:
        assert _password_step(c, "coach", COACH_PASSWORD).startswith("/login/2fa")
        monkeypatch.setattr("app.core.auth.totp.verify_password", free)
        data = {"code": "aaaaabbbbb", "csrf_token": page_csrf(c, "/login/2fa"), "next": "/"}
        assert c.post("/login/2fa", data=data, follow_redirects=False).status_code != 303
    assert len(compared) == 10


def test_a_new_password_is_hashed_with_nothing_held(
    coach_client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    def free(password: str) -> str:
        with get_db().session() as other:
            begin_write(other)
            other.rollback()
        return hash_password(password)

    monkeypatch.setattr("app.core.auth.service.hash_password", free)
    monkeypatch.setattr("app.core.auth.totp.hash_password", free)
    _set_up(coach_client)
    body = {"current_password": COACH_PASSWORD, "new_password": NEW_PASSWORD}
    r = coach_client.post("/api/v1/auth/password", json=body)
    assert r.status_code in (200, 204), r.text


def _next_phone(c: TestClient) -> str:
    _secret, codes = _set_up(c)
    body = {"password": COACH_PASSWORD, "code": codes[0]}
    r = c.post("/api/v1/auth/2fa/replace", json=body)
    assert r.status_code == 200, r.text
    return str(r.json()["secret"])


def test_codes_for_a_waiting_phone_are_counted(
    coach_client: TestClient, db: Session, seed: Seed, settings: Settings
) -> None:
    secret = _next_phone(coach_client)
    url = "/api/v1/auth/2fa/confirm"
    for _ in range(settings.login_max_attempts):
        assert coach_client.post(url, json={"code": "000000"}).json()["code"].startswith("auth.2fa")
    r = coach_client.post(url, json={"code": _code(secret)})
    assert r.status_code == 400 and r.json()["code"] == "auth.login.locked"


def test_the_key_of_a_waiting_phone_lives_half_an_hour(
    coach_client: TestClient, db: Session, seed: Seed, settings: Settings
) -> None:
    secret = _next_phone(coach_client)
    coach = _coach(db, seed)
    old = coach.totp_secret
    fernet = totp._fernet(settings.resolved_secret_key())
    late = int(time() - 31 * 60)
    coach.totp_next_secret = "f1:" + fernet.encrypt_at_time(secret.encode(), late).decode()
    db.commit()
    r = coach_client.post("/api/v1/auth/2fa/confirm", json={"code": _code(secret)})
    assert r.status_code == 400 and r.json()["code"] == "auth.2fa.next_expired"
    coach = _coach(db, seed)
    assert coach.totp_enabled and coach.totp_secret == old


def test_a_new_password_set_before_the_letter_went_out_stays(
    app: FastAPI,
    stranger: TestClient,
    mailbox: list[Any],
    db: Session,
    seed: Seed,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    path = _alarm(mailbox)
    real = reset_module.deliver

    def slow(*a: Any, **kw: Any) -> Any:
        with get_db().session() as own:
            user = own.get(User, seed.coach.id)
            assert user is not None
            user.password_hash = hash_password("Sunflower-Kettle-58")
            own.commit()
        return real(*a, **kw)

    monkeypatch.setattr(reset_module, "deliver", slow)
    _press(app, path)
    with TestClient(app) as c:
        body = {"username": "coach", "password": "Sunflower-Kettle-58"}
        assert c.post("/api/v1/auth/login", json=body).status_code == 200


def _own_code(db: Session, seed: Seed, settings: Settings, step: int = 0) -> str:
    """The code of the phone two-step sign-in works with now."""
    stored = _coach(db, seed).totp_secret
    assert stored
    return _code(totp.decrypt_secret(stored, settings.resolved_secret_key()), step)


def _another_phone(c: TestClient, code: str) -> None:
    """A new browser signs in with a recovery code."""
    _password_step(c, "coach", COACH_PASSWORD)
    data = {"code": code, "csrf_token": page_csrf(c, "/login/2fa"), "next": "/"}
    assert c.post("/login/2fa", data=data, follow_redirects=False).status_code == 303
    c.headers["X-CSRF-Token"] = c.get("/api/v1/auth/me").json()["csrf_token"]


def _move_second_step(c: TestClient, code: str) -> None:
    r = c.post("/api/v1/auth/2fa/replace", json={"password": COACH_PASSWORD, "code": code})
    assert r.status_code == 200, r.text
    r = c.post("/api/v1/auth/2fa/confirm", json={"code": _code(r.json()["secret"])})
    assert r.status_code == 200, r.text


def _answer_both(c: TestClient, order: str) -> None:
    later, first = _devices(c)
    now = COACH_PASSWORD
    for device in (later, first) if order == "later_first" else (first, later):
        if device in _devices(c):
            assert _answer(c, device, now).status_code == 200
            now = NEW_PASSWORD
    assert _devices(c) == []


BOTH_ORDERS = pytest.mark.parametrize("order", ["later_first", "first_first"])


@BOTH_ORDERS
@pytest.mark.parametrize("own", [False, True])
def test_the_address_after_two_devices_does_not_depend_on_the_order(
    app: FastAPI,
    coach_client: TestClient,
    stranger: TestClient,
    db: Session,
    seed: Seed,
    order: str,
    own: bool,
) -> None:
    _change_email(stranger, "evil1@example.net")
    if own:  # the owner's change from a known device stands
        _change_email(coach_client, "own@example.com")
    with TestClient(app) as second:
        web_login(second, "coach", COACH_PASSWORD)
        _change_email(second, "evil2@example.net")
    _answer_both(coach_client, order)
    assert _coach(db, seed).email == ("own@example.com" if own else "coach@example.com")


@BOTH_ORDERS
@pytest.mark.parametrize("own", [False, True])
def test_the_second_step_after_two_devices_does_not_depend_on_the_order(
    app: FastAPI,
    coach_client: TestClient,
    stranger: TestClient,
    db: Session,
    seed: Seed,
    settings: Settings,
    order: str,
    own: bool,
) -> None:
    _secret, codes = _set_up(stranger)
    key = None
    if own:
        _move_second_step(coach_client, codes[2])
        key = _coach(db, seed).totp_secret
        codes = list(
            coach_client.post(
                "/api/v1/auth/2fa/recovery-codes", json={"code": _own_code(db, seed, settings, 1)}
            ).json()["recovery_codes"]
        )
    with TestClient(app) as second:
        _another_phone(second, codes[0])
        _move_second_step(second, codes[1])
    _answer_both(coach_client, order)
    coach = _coach(db, seed)
    assert (coach.totp_enabled, coach.totp_secret) == (own, key)
    assert db.scalar(select(func.count()).where(RecoveryCode.user_id == coach.id)) == 0


@BOTH_ORDERS
def test_codes_of_a_second_device_go_with_the_key_of_the_first(
    app: FastAPI,
    coach_client: TestClient,
    stranger: TestClient,
    db: Session,
    seed: Seed,
    settings: Settings,
    order: str,
) -> None:
    secret, codes = _set_up(coach_client)
    key = _coach(db, seed).totp_secret
    _back_in(stranger, db, seed, secret)
    stranger.headers["X-CSRF-Token"] = stranger.get("/api/v1/auth/me").json()["csrf_token"]
    _move_second_step(stranger, codes[0])
    r = stranger.post(
        "/api/v1/auth/2fa/recovery-codes", json={"code": _own_code(db, seed, settings, 1)}
    )
    with TestClient(app) as second:
        _another_phone(second, r.json()["recovery_codes"][0])
        coach = _coach(db, seed)
        coach.totp_last_step = None
        db.commit()
        body = {"code": _own_code(db, seed, settings)}
        assert second.post("/api/v1/auth/2fa/recovery-codes", json=body).status_code == 200
    _answer_both(coach_client, order)
    coach = _coach(db, seed)
    assert coach.totp_enabled and coach.totp_secret == key
    assert db.scalar(select(func.count()).where(RecoveryCode.user_id == coach.id)) == 0


@BOTH_ORDERS
@pytest.mark.parametrize("closed", [False, True])
def test_the_chat_after_two_devices_does_not_depend_on_the_order(
    app: FastAPI,
    bot: None,
    coach_client: TestClient,
    stranger: TestClient,
    db: Session,
    seed: Seed,
    order: str,
    closed: bool,
) -> None:
    """``closed``: the first chat of the stranger cannot be used in between."""
    _link(db, coach_client, OLD_CHAT)
    _link(db, stranger, NEW_CHAT)
    with TestClient(app) as second:
        web_login(second, "coach", COACH_PASSWORD)
        _link(db, second, "700100203")
    if closed:
        db.add(TgConversation(club_id=seed.club.id, chat_id=NEW_CHAT, blocked=True))
        db.commit()
    _answer_both(coach_client, order)
    assert _chat(db, seed.coach) == OLD_CHAT


def test_a_refusal_by_a_letter_does_not_doubt_the_second_step_later(
    app: FastAPI,
    coach_client: TestClient,
    stranger: TestClient,
    mailbox: list[Any],
    db: Session,
    seed: Seed,
) -> None:
    """The letter is pressed by a reader of a former mailbox about the owner's own new
    phone. An answer in the program about another device leaves its protection on."""
    path = _alarm(mailbox)
    _secret, codes = _set_up(stranger)
    key = _coach(db, seed).totp_secret
    mailbox.clear()
    _press(app, path)
    link = next(m for letter in mailbox if (m := RESET_RE.search(_text(letter))))
    known = {DEVICE_COOKIE: coach_client.cookies[DEVICE_COOKIE]}
    with TestClient(app, cookies=known) as own, TestClient(app) as other:
        body = {"token": link.group(0).rsplit("/", 1)[1], "new_password": NEW_PASSWORD}
        assert own.post("/api/v1/auth/password/reset", json=body).status_code == 204
        for c, code in ((own, codes[0]), (other, codes[1])):
            _password_step(c, "coach", NEW_PASSWORD)
            data = {"code": code, "csrf_token": page_csrf(c, "/login/2fa"), "next": "/"}
            assert c.post("/login/2fa", data=data, follow_redirects=False).status_code == 303
        own.headers["X-CSRF-Token"] = own.get("/api/v1/auth/me").json()["csrf_token"]
        newest, phone = _devices(own)
        assert _answer(own, newest, NEW_PASSWORD).status_code == 200
        coach = _coach(db, seed)
        assert coach.totp_enabled and coach.totp_secret == key
        assert _devices(own) == [phone]  # still to be answered


@pytest.mark.parametrize("what", ["weak", "bad_email", "same_email", "not_mine_weak", "gone"])
def test_a_right_password_never_counts_as_a_wrong_try(
    coach_client: TestClient,
    stranger: TestClient,
    db: Session,
    seed: Seed,
    settings: Settings,
    monkeypatch: pytest.MonkeyPatch,
    what: str,
) -> None:
    (device,) = _devices(coach_client)
    if what == "gone":  # answered by another request in the middle
        real = AuthService.ask_password

        def late(self: AuthService, *a: Any, **kw: Any) -> Any:
            found = real(self, *a, **kw)
            self.db.execute(delete(KnownDevice).where(KnownDevice.id == device))
            return found

        monkeypatch.setattr(AuthService, "ask_password", late)
    for _ in range(settings.login_max_attempts + 1):
        if what == "weak":
            body = {"current_password": COACH_PASSWORD, "new_password": "short"}
            r = coach_client.post("/api/v1/auth/password", json=body)
        elif what in ("not_mine_weak", "gone"):
            new = "short" if what == "not_mine_weak" else NEW_PASSWORD
            body = {"current_password": COACH_PASSWORD, "new_password": new}
            r = coach_client.post(f"/api/v1/auth/devices/{device}/not-mine", json=body)
        else:
            email = "nonsense" if what == "bad_email" else "coach@example.com"
            body = {"email": email, "current_password": COACH_PASSWORD}
            r = coach_client.put("/api/v1/auth/email", json=body)
        assert "auth.login.locked" not in r.text and r.status_code in (200, 400, 404), r.text
    db.rollback()
    failed = select(func.count()).select_from(LoginAttempt).where(LoginAttempt.success.is_(False))
    assert (db.scalar(failed), db.scalar(select(func.max(UserSession.failed_confirms)))) == (0, 0)


@pytest.mark.parametrize("delivered", [True, False])
def test_the_old_password_is_shut_while_the_letter_goes_out(
    app: FastAPI,
    stranger: TestClient,
    mailbox: list[Any],
    monkeypatch: pytest.MonkeyPatch,
    delivered: bool,
) -> None:
    path = _alarm(mailbox)
    real = reset_module.deliver
    body = {"username": "coach", "password": COACH_PASSWORD}
    seen: list[int] = []

    def sign_in() -> int:
        with TestClient(app) as c:
            return c.post("/api/v1/auth/login", json=body).status_code

    def slow(*a: Any, **kw: Any) -> bool:
        seen.append(sign_in())
        return real(*a, **kw) if delivered else False

    with monkeypatch.context() as m, TestClient(app) as guest:
        m.setattr(reset_module, "deliver", slow)
        r = guest.post(path, data={"csrf_token": page_csrf(guest, path)})
    assert f'data-sign-in-alarm="{"sent" if delivered else "change"}"' in r.text
    assert seen and 200 not in seen
    # No way took the letter: nobody is left without a way in.
    assert (sign_in() == 200) is not delivered


def test_a_stop_while_the_letter_goes_out_leaves_the_way_by_a_forgotten_password(
    app: FastAPI, stranger: TestClient, mailbox: list[Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    path = _alarm(mailbox)

    def stop(*_a: Any, **_kw: Any) -> bool:
        raise RuntimeError("the program stops here")

    with monkeypatch.context() as m, pytest.raises(RuntimeError):
        m.setattr(reset_module, "deliver", stop)
        _press(app, path)
    mailbox.clear()
    with TestClient(app) as c:
        body = {"username": "coach", "password": COACH_PASSWORD}
        assert c.post("/api/v1/auth/login", json=body).status_code != 200
        r = c.post("/api/v1/auth/password/forgot", json={"identifier": "coach"})
        assert r.status_code < 300, r.text
        link = next(m for letter in mailbox if (m := RESET_RE.search(_text(letter))))
        body = {"token": link.group(0).rsplit("/", 1)[1], "new_password": NEW_PASSWORD}
        assert c.post("/api/v1/auth/password/reset", json=body).status_code == 204
        body = {"username": "coach", "password": NEW_PASSWORD}
        assert c.post("/api/v1/auth/login", json=body).status_code == 200


def test_the_page_says_when_the_second_step_stayed(
    app: FastAPI, coach_client: TestClient, stranger: TestClient
) -> None:
    with TestClient(app) as second:
        web_login(second, "coach", COACH_PASSWORD)
        _set_up(second)
    first = _devices(coach_client)[-1]
    path = f"/account/devices/{first}/not-mine"
    data = {
        "current_password": COACH_PASSWORD,
        "new_password": NEW_PASSWORD,
        "confirm_password": NEW_PASSWORD,
        "csrf_token": page_csrf(coach_client, path),
    }
    assert "ще не повернуто" in coach_client.post(path, data=data).text


def test_a_link_that_works_is_never_crowded_out(
    app: FastAPI,
    coach_client: TestClient,
    stranger: TestClient,
    mailbox: list[Any],
    db: Session,
    seed: Seed,
) -> None:
    for n in range(devices.MAX_DEVICES + 5):
        db.add(
            KnownDevice(
                user_id=seed.coach.id,
                token_hash=hash_token(str(n)),
                kind="x",
                noticed_at=utcnow(),
                last_seen_at=utcnow(),
                # Not of today: a day takes no more new browsers than its limit.
                created_at=utcnow() - timedelta(days=2),
            )
        )
    db.commit()
    for _ in range(4):
        with TestClient(app) as c:
            body = {"username": "coach", "password": COACH_PASSWORD}
            assert c.post("/api/v1/auth/login", json=body).status_code == 200
    links = [m.group(1) for letter in mailbox if (m := ALARM_RE.search(_text(letter)))]
    assert len(links) == devices.MAX_MESSAGES
    with TestClient(app) as guest:
        assert [guest.get(p).status_code for p in links] == [200] * len(links)
    kept = db.scalar(select(func.count()).where(KnownDevice.user_id == seed.coach.id)) or 0
    assert kept <= devices.MAX_DEVICES
    # One notice, with the number of the others.
    page = coach_client.get("/").text
    assert page.count("data-new-device") == 1 and "data-more-devices" in page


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


def test_wrong_passwords_from_elsewhere_do_not_keep_the_owner_from_confirming(
    app: FastAPI, admin_client: TestClient, db: Session, seed: Seed, settings: Settings
) -> None:
    """Also from the address of the owner: behind a proxy everybody may have one."""
    _stale(db, seed.admin)
    with TestClient(app) as stranger:
        body = {"username": "admin", "password": "Wrong-Horse-77"}
        for _ in range(settings.login_max_attempts + 1):
            assert stranger.post("/api/v1/auth/login", json=body).status_code == 400
        # The sign-in form stays closed, for the right password too.
        body["password"] = ADMIN_PASSWORD
        r = stranger.post("/api/v1/auth/login", json=body)
        assert r.status_code == 400 and "Забагато" in r.text
    r = admin_client.post("/api/v1/auth/confirm", json={"secret": ADMIN_PASSWORD})
    assert r.status_code == 200, r.text
    new = {"current_password": ADMIN_PASSWORD, "new_password": "Sunflower-Kettle-58"}
    assert admin_client.post("/api/v1/auth/password", json=new).status_code in (200, 204)


@pytest.mark.parametrize("web", [False, True])
def test_wrong_passwords_for_a_telegram_link_are_limited(
    coach_client: TestClient,
    db: Session,
    settings: Settings,
    web: bool,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("SCM_NOTIFY_TELEGRAM_BOT_TOKEN", "1:x")  # the page has the form
    get_notify_settings.cache_clear()
    url = "/me/notifications/telegram" if web else "/api/v1/notifications/telegram/link"

    def link(password: str) -> Any:
        body = {"current_password": password}
        return coach_client.post(url, **{"data" if web else "json": body}, follow_redirects=False)

    for _ in range(settings.login_max_attempts):
        assert link("Wrong-Horse-77").status_code in (400, 422)
    r = link(COACH_PASSWORD)
    assert r.status_code in (400, 422), r.text
    assert ("Забагато" if web else "auth.login.locked") in r.text
    assert _actions(db, "confirm_failed") == settings.login_max_attempts
    assert not db.scalar(select(func.count()).where(NotificationPref.link_code.is_not(None)))
    # One limit for everything the session is asked.
    r = coach_client.post("/api/v1/auth/confirm", json={"secret": COACH_PASSWORD})
    assert r.json()["code"] == "auth.login.locked"


def test_the_tries_of_a_session_count_wherever_it_goes(
    admin_client: TestClient, db: Session, seed: Seed, settings: Settings
) -> None:
    _stale(db, seed.admin)
    for _ in range(settings.login_max_attempts):
        admin_client.post("/api/v1/auth/confirm", json={"secret": "Wrong-Horse-77"})
    db.execute(update(LoginAttempt).values(ip="198.51.100.7"))  # another address each time
    db.commit()
    good = {"secret": ADMIN_PASSWORD}
    r = admin_client.post("/api/v1/auth/confirm", json=good)
    assert r.json()["code"] == "auth.login.locked"
    # They end after the lockout; those of a clock that was far ahead do not hold at all.
    far = timedelta(minutes=settings.login_lockout_minutes + 1)
    for moment in (utcnow() - far, utcnow() + far):
        db.execute(
            update(UserSession).values(
                failed_confirms=settings.login_max_attempts, failed_confirm_at=moment
            )
        )
        db.commit()
        assert admin_client.post("/api/v1/auth/confirm", json=good).status_code == 200


def test_a_confirmation_from_the_future_does_not_count(
    admin_client: TestClient, db: Session
) -> None:
    db.execute(update(UserSession).values(confirmed_at=utcnow() + timedelta(days=30)))
    db.commit()
    assert admin_client.get("/api/v1/auth/confirm").json()["confirmed"] is False


def test_without_scripts_a_file_is_to_be_chosen_again(
    admin_client: TestClient, db: Session, seed: Seed
) -> None:
    _stale(db, seed.admin)
    r = admin_client.post(
        "/admin/users",
        data={"username": "newcoach", "password": "Sunflower-Kettle-58"},
        files={"photo": ("a.png", b"x", "image/png")},
        headers={"Referer": "http://testserver/admin/users"},
    )
    assert r.status_code == 403 and "data-confirm-files" in r.text
    assert "Sunflower" not in r.text and 'action="/account/confirm"' in r.text
    assert 'name="next" value="/admin/users"' in r.text


def test_without_scripts_the_filled_form_is_not_lost(
    admin_client: TestClient, db: Session, seed: Seed
) -> None:
    _stale(db, seed.admin)
    data = {"display_name": 'Нове "ім\'я" <b>', "role": "coach", "username": "newcoach"}
    data["password"] = "Sunflower-Kettle-58"
    r = admin_client.post("/admin/users", data=data)
    assert r.status_code == 403 and "data-confirm-again-page" in r.text
    assert "<b>" not in r.text.split("data-confirm-again-page")[1]
    # A password is asked again, never written into the page.
    assert data["password"] not in r.text
    assert re.search(r'<input class="input"[^>]* name="password" type="password"', r.text)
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
    ("get", "/expenses/export.csv", lambda s: {}),
    ("get", "/api/v1/expenses/export.csv", lambda s: {}),
    ("post", "/admin/cloud/connect", lambda s: {}),
    ("post", "/admin/cloud/disconnect", lambda s: {}),
    ("post", "/admin/cloud/settings", lambda s: {}),
    ("post", "/admin/cloud/areas/backups/upload-all", lambda s: {}),
    ("post", "/api/v1/cloud/connect", lambda s: {}),
    ("post", "/api/v1/cloud/disconnect", lambda s: {}),
    ("put", "/api/v1/cloud/settings", lambda s: {"areas": {}}),
    ("post", "/api/v1/cloud/areas/backups/upload-all", lambda s: {}),
    ("post", "/setup/storage", lambda s: {}),
    ("put", "/api/v1/admin/storage-location", lambda s: {"mirror_dir": "x"}),
    ("post", "/api/v1/admin/storage-location/copy", lambda s: {}),
    ("post", "/admin/club-mail", lambda s: {}),
    ("put", "/api/v1/notifications/club-mail", lambda s: {}),
    ("post", "/admin/payment-details", lambda s: {}),
    ("put", "/api/v1/membership/payment-details", lambda s: {}),
]


def test_every_sensitive_action_asks_again(
    admin_client: TestClient, db: Session, seed: Seed
) -> None:
    _stale(db, seed.admin)
    before = db.scalar(select(func.count()).select_from(User))
    for method, path, data in STALE_CALLS:
        url = path.replace("{coach}", seed.coach.id)
        api = url.startswith("/api/")
        kw: dict[str, Any] = {} if method == "get" else {"json" if api else "data": data(seed)}
        r = admin_client.request(method, url, headers={"HX-Request": "true"}, **kw)
        if api:
            assert r.status_code == 403 and r.json()["detail"] == "confirmation_required", url
            continue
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
