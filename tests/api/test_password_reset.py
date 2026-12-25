"""Password reset by e-mail (B24): the account's address, the club's outgoing mail entered
on a page, and the reset link. Written from the side that must be refused wherever a rule
keeps somebody out."""

from __future__ import annotations

import argparse
import json
import logging
import re
import smtplib
from collections.abc import Iterator
from datetime import timedelta
from email.message import EmailMessage
from pathlib import Path
from typing import Any

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import select, text, update
from sqlalchemy.orm import Session

from app import cli
from app.core.auth import reset
from app.core.config import Settings
from app.core.db import utcnow
from app.core.invitations.links import MaskInviteToken
from app.core.models import AuditLog, PasswordReset, Role, User
from app.modules.notifications.channels import EmailChannel, OutgoingMessage
from app.modules.notifications.delivery import channels_for
from app.modules.notifications.models import ClubMail
from app.modules.notifications.outgoing import TEST_OUTBOX, config_for
from app.modules.notifications.settings import NotifySettings, get_notify_settings
from tests.conftest import (
    ADMIN_PASSWORD,
    COACH_PASSWORD,
    Seed,
    add_user,
    clock_was_ahead,
    make_settings,
    page_csrf,
    web_login,
)

APP_PASSWORD = "abcd efgh ijkl mnop"  # what Google shows: four groups of four
NEW_PASSWORD = "Brand-New-Pass-2027"
PUBLIC = "https://club.example"
LINK_RE = re.compile(re.escape(PUBLIC) + r"/password/reset/([A-Za-z0-9_-]+)")


@pytest.fixture
def settings(tmp_path: Path, template_db: Path) -> Settings:
    import shutil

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


def _mail_on(admin: TestClient, **over: str) -> None:
    data = {"preset": "gmail", "address": "Club@Example.com", "password": APP_PASSWORD, **over}
    r = admin.post("/admin/club-mail", data=data, follow_redirects=False)
    assert r.status_code == 303, r.text


def _set_email(db: Session, user: User, email: str | None) -> None:
    db.execute(text('UPDATE "user" SET email = :e WHERE id = :i'), {"e": email, "i": user.id})
    db.commit()


def _forgot(client: TestClient, identifier: str) -> Any:
    token = page_csrf(client, "/password/forgot")
    return client.post("/password/forgot", data={"identifier": identifier, "csrf_token": token})


def _links(letter_text: str) -> list[str]:
    return LINK_RE.findall(letter_text)


def _reset(client: TestClient, token: str, password: str = NEW_PASSWORD) -> Any:
    csrf = page_csrf(client)  # the pre-session token, the same on every public page
    return client.post(
        f"/password/reset/{token}",
        data={"new_password": password, "confirm_password": password, "csrf_token": csrf},
        follow_redirects=False,
    )


def _login(client: TestClient, username: str, password: str) -> Any:
    return client.post("/api/v1/auth/login", json={"username": username, "password": password})


# ---- R1: the feature exists only with mail -----------------------------------------------


def test_forgot_link_and_routes_only_while_mail_is_configured(
    app: FastAPI, admin_client: TestClient
) -> None:
    with TestClient(app) as guest:
        assert "data-forgot-link" not in guest.get("/login").text
        assert guest.get("/password/forgot").status_code == 404
        assert guest.get("/password/reset/whatever").status_code == 404
        r = guest.post("/api/v1/auth/password/forgot", json={"identifier": "coach"})
        assert r.status_code == 404
    _mail_on(admin_client)
    with TestClient(app) as guest:
        assert "data-forgot-link" in guest.get("/login").text
        assert guest.get("/password/forgot").status_code == 200
    # Links are never built from the request's Host header: without SCM_PUBLIC_URL the
    # feature is off again.
    app.state.settings.public_url = None
    with TestClient(app) as guest:
        assert "data-forgot-link" not in guest.get("/login").text
        assert guest.get("/password/forgot").status_code == 404


# ---- R2: no enumeration -----------------------------------------------


def test_same_answer_for_unknown_no_address_and_deactivated(
    app: FastAPI, admin_client: TestClient, db: Session, seed: Seed
) -> None:
    _mail_on(admin_client)
    gone = add_user(db, seed.club, "gone", COACH_PASSWORD, Role.COACH)
    _set_email(db, gone, "gone@example.com")
    db.execute(text('UPDATE "user" SET is_active = false WHERE id = :i'), {"i": gone.id})
    db.commit()  # deactivated, with an address
    answers = []
    with TestClient(app) as guest:
        for who in ("nobody", "coach", "gone", "gone@example.com", "nobody@example.com", ""):
            r = _forgot(guest, who)
            answers.append((r.status_code, "data-reset-sent" in r.text))
    assert set(answers) == {(200, True)}
    assert list(TEST_OUTBOX) == []
    assert db.scalar(select(PasswordReset).where(PasswordReset.token_hash.is_not(None))) is None


# ---- R3, R4: one link, once, for 30 minutes -----------------------------------------------


def test_link_works_once(app: FastAPI, admin_client: TestClient, db: Session, seed: Seed) -> None:
    _mail_on(admin_client)
    _set_email(db, seed.coach, "coach@example.com")
    with TestClient(app) as guest:
        r = _forgot(guest, "COACH")
        assert r.status_code == 200 and "data-reset-sent" in r.text
        assert len(TEST_OUTBOX) == 1
        to, subject, body = TEST_OUTBOX[0]
        assert to == "coach@example.com" and seed.club.name in subject
        (token,) = _links(body)
        assert "testclient" not in body  # not an IP address: never written into a letter
        page = guest.get(f"/password/reset/{token}")
        assert page.status_code == 200 and page.headers["referrer-policy"] == "no-referrer"
        assert "data-pw-rules" in page.text and "data-reset-invalid" not in page.text
        r = _reset(guest, token)
        assert r.status_code == 303 and r.headers["location"] == "/login"
        again = guest.get(f"/password/reset/{token}")
        assert "data-reset-invalid" in again.text
        r = guest.post(
            f"/password/reset/{token}",
            data={
                "new_password": "Another-Pass-2027x",
                "confirm_password": "Another-Pass-2027x",
                "csrf_token": page_csrf(guest),
            },
        )
        assert r.status_code == 400 and "data-reset-invalid" in r.text
    # The confirmation letter, and only a hash in the database.
    assert len(TEST_OUTBOX) == 2 and TEST_OUTBOX[1][0] == "coach@example.com"
    assert not _links(TEST_OUTBOX[1][2])
    rows = list(db.scalars(select(PasswordReset).where(PasswordReset.user_id == seed.coach.id)))
    assert len(rows) == 1 and rows[0].token_hash != token and rows[0].used_at is not None
    actions = set(db.scalars(select(AuditLog.action).where(AuditLog.entity_id == seed.coach.id)))
    assert {"password_reset_requested", "password_reset_by_link"} <= actions


def test_expired_link_and_newer_request(
    app: FastAPI, admin_client: TestClient, db: Session, seed: Seed
) -> None:
    _mail_on(admin_client)
    _set_email(db, seed.coach, "coach@example.com")
    with TestClient(app) as guest:
        _forgot(guest, "coach")
        (first,) = _links(TEST_OUTBOX[-1][2])
        _forgot(guest, "coach@example.com")
        (second,) = _links(TEST_OUTBOX[-1][2])
        assert first != second
        assert "data-reset-invalid" in guest.get(f"/password/reset/{first}").text
        assert "data-reset-invalid" not in guest.get(f"/password/reset/{second}").text
        db.execute(
            update(PasswordReset)
            .where(PasswordReset.cancelled_at.is_(None))
            .values(expires_at=utcnow() - timedelta(seconds=1))
        )
        db.commit()
        assert "data-reset-invalid" in guest.get(f"/password/reset/{second}").text
        assert _reset(guest, second).status_code == 400
    assert _login(TestClient(app), "coach", COACH_PASSWORD).status_code == 200


def test_rows_say_thirty_minutes(
    app: FastAPI, admin_client: TestClient, db: Session, seed: Seed
) -> None:
    _mail_on(admin_client)
    _set_email(db, seed.coach, "coach@example.com")
    with TestClient(app) as guest:
        assert guest.post("/api/v1/auth/password/forgot", json={"identifier": "coach"}).json() == {
            "ok": True
        }
    row = db.scalar(select(PasswordReset).where(PasswordReset.user_id == seed.coach.id))
    assert row is not None and row.expires_at is not None
    minutes = (row.expires_at - row.created_at).total_seconds() / 60
    assert minutes == pytest.approx(30)
    assert "30 хв" in TEST_OUTBOX[0][2]


# ---- R5: limits -----------------------------------------------


def test_limits_per_account_and_per_address(
    app: FastAPI, admin_client: TestClient, db: Session, seed: Seed, monkeypatch: pytest.MonkeyPatch
) -> None:
    _mail_on(admin_client)
    _set_email(db, seed.coach, "coach@example.com")
    with TestClient(app) as guest:
        for _ in range(4):
            r = _forgot(guest, "coach")
            assert r.status_code == 200 and "data-reset-sent" in r.text
        assert len(TEST_OUTBOX) == 3  # the 4th request for the account sent nothing
        for i in range(6):  # 4 + 6 = 10 requests from this address
            _forgot(guest, f"nobody{i}")
        _set_email(db, seed.admin, "admin@example.com")
        r = _forgot(guest, "admin")  # the 11th from the address: nothing
        assert r.status_code == 200 and "data-reset-sent" in r.text
        api = guest.post("/api/v1/auth/password/forgot", json={"identifier": "admin"})
        assert api.status_code == 202
    assert len(TEST_OUTBOX) == 3
    svc = reset.PasswordResetService(db, app.state.settings)
    assert svc._count(user_id=seed.coach.id) == 3
    clock_was_ahead(monkeypatch, reset)
    assert svc._count(user_id=seed.coach.id) == 0


# ---- R6: after a reset -----------------------------------------------


def test_after_reset_sessions_end_lockout_clears_2fa_stays(
    app: FastAPI, admin_client: TestClient, db: Session, seed: Seed
) -> None:
    _mail_on(admin_client)
    _set_email(db, seed.coach, "coach@example.com")
    with TestClient(app) as before:
        web_login(before, "coach", COACH_PASSWORD)
        with TestClient(app) as guest:
            for _ in range(5):  # lock the login out
                assert _login(guest, "coach", "wrong-Pass-2026x").status_code == 400
            assert _login(guest, "coach", COACH_PASSWORD).status_code == 400
            _forgot(guest, "coach")
            (token,) = _links(TEST_OUTBOX[-1][2])
            assert _reset(guest, token).status_code == 303
            assert _login(guest, "coach", COACH_PASSWORD).status_code == 400
            ok = _login(guest, "coach", NEW_PASSWORD)
            assert ok.status_code == 200 and ok.json()["two_factor_required"] is False
        assert before.get("/api/v1/auth/me").status_code == 401  # signed out everywhere
    db.execute(text('UPDATE "user" SET totp_enabled = true WHERE id = :i'), {"i": seed.coach.id})
    db.commit()
    with TestClient(app) as guest:
        _forgot(guest, "coach")
        (token,) = _links(TEST_OUTBOX[-1][2])
        assert _reset(guest, token, "Third-Pass-2027-x").status_code == 303
        r = _login(guest, "coach", "Third-Pass-2027-x")
        assert r.status_code == 200 and r.json()["two_factor_required"] is True


def test_weak_or_mismatched_password_keeps_the_link(
    app: FastAPI, admin_client: TestClient, db: Session, seed: Seed
) -> None:
    _mail_on(admin_client)
    _set_email(db, seed.coach, "coach@example.com")
    with TestClient(app) as guest:
        _forgot(guest, "coach")
        (token,) = _links(TEST_OUTBOX[-1][2])
        r = _reset(guest, token, "short")
        assert r.status_code == 400 and "data-reset-invalid" not in r.text
        assert 'id="password-errors"' in r.text
        assert 'aria-describedby="f-new-rules password-errors" aria-invalid="true"' in r.text
        csrf = page_csrf(guest, f"/password/reset/{token}")
        r = guest.post(
            f"/password/reset/{token}",
            data={"new_password": NEW_PASSWORD, "confirm_password": "x", "csrf_token": csrf},
        )
        assert r.status_code == 400
        assert 'aria-describedby="f-new-rules"' in r.text
        assert 'aria-invalid="true" aria-describedby="password-errors"' in r.text
        api = guest.post(
            "/api/v1/auth/password/reset", json={"token": token, "new_password": NEW_PASSWORD}
        )
        assert api.status_code == 204
        api = guest.post(
            "/api/v1/auth/password/reset", json={"token": token, "new_password": NEW_PASSWORD}
        )
        assert api.status_code == 400 and api.json()["errors"] == ["auth.reset.invalid"]


# ---- R7: one address, two accounts -----------------------------------------------


def test_one_address_two_accounts_one_letter(
    app: FastAPI, admin_client: TestClient, db: Session, seed: Seed
) -> None:
    _mail_on(admin_client)
    parent = add_user(db, seed.club, "parent", "Parent-Pass-2026x", Role.ATHLETE)
    _set_email(db, seed.coach, "family@example.com")
    _set_email(db, parent, "family@example.com")
    with TestClient(app) as guest:
        _forgot(guest, "Family@Example.com")
        assert len(TEST_OUTBOX) == 1
        body = TEST_OUTBOX[0][2]
        assert "«coach»" in body and "«parent»" in body
        tokens = _links(body)
        assert len(tokens) == 2
        # The links follow the order of the accounts in the letter: coach, then parent.
        assert _reset(guest, tokens[1]).status_code == 303
    assert _login(TestClient(app), "parent", NEW_PASSWORD).status_code == 200
    assert _login(TestClient(app), "coach", COACH_PASSWORD).status_code == 200


# ---- R8: a parent's account -----------------------------------------------


def test_parent_sets_own_address_and_resets(
    app: FastAPI, admin_client: TestClient, db: Session, seed: Seed
) -> None:
    _mail_on(admin_client)
    add_user(db, seed.club, "mama", "Mama-Pass-2026xx", Role.ATHLETE)
    with TestClient(app) as mama:
        web_login(mama, "mama", "Mama-Pass-2026xx")
        page = mama.get("/account/password")
        assert page.status_code == 200 and 'id="f-email"' in page.text
        r = mama.post(
            "/account/email",
            data={"email": "mama@example.com", "current_password": "wrong"},
        )
        assert r.status_code == 400
        r = mama.put(
            "/api/v1/auth/email",
            json={"email": "Mama@Example.com", "current_password": "Mama-Pass-2026xx"},
        )
        assert r.status_code == 200 and r.json()["email"] == "mama@example.com"
        assert mama.get("/api/v1/auth/me").json()["email"] == "mama@example.com"
        bad = mama.put(
            "/api/v1/auth/email",
            json={"email": "a@b.c, x@y.z", "current_password": "Mama-Pass-2026xx"},
        )
        assert bad.status_code == 400 and bad.json()["errors"] == {"email": "auth.email.invalid"}
        # A new address: both are told.
        r = mama.post(
            "/account/email",
            data={"email": "mama2@example.com", "current_password": "Mama-Pass-2026xx"},
            follow_redirects=False,
        )
        assert r.status_code == 303
    assert [m[0] for m in list(TEST_OUTBOX)[-2:]] == ["mama@example.com", "mama2@example.com"]
    with TestClient(app) as guest:
        _forgot(guest, "mama2@example.com")
        (token,) = _links(TEST_OUTBOX[-1][2])
        assert _reset(guest, token).status_code == 303
    assert _login(TestClient(app), "mama", NEW_PASSWORD).status_code == 200


# ---- R9, R10, R11: the club's mail -----------------------------------------------


def test_app_password_is_nowhere_readable(
    app: FastAPI,
    admin_client: TestClient,
    db: Session,
    seed: Seed,
    caplog: pytest.LogCaptureFixture,
) -> None:
    caplog.set_level(logging.DEBUG)
    _mail_on(admin_client)
    secret = APP_PASSWORD.replace(" ", "")
    page = admin_client.get("/admin/club-mail")
    assert page.status_code == 200 and secret not in page.text
    assert "16" in page.text  # "saved (16 characters)"
    api = admin_client.get("/api/v1/notifications/club-mail")
    assert api.status_code == 200 and api.json()["has_password"] is True
    assert secret not in api.text and "password_sealed" not in api.text
    row = db.scalar(select(ClubMail))
    assert row is not None and row.password_sealed and row.password_sealed.startswith("n1:")
    assert secret not in row.password_sealed and row.address == "club@example.com"
    audit = json.dumps([a.changes for a in db.scalars(select(AuditLog))], default=str)
    assert "club_mail" in json.dumps(list(db.scalars(select(AuditLog.entity_type))), default=str)
    assert secret not in audit and row.password_sealed not in audit
    # The log says that the password was set, by the name of the field alone.
    [saved] = db.scalars(select(AuditLog.changes).where(AuditLog.entity_type == "club_mail"))
    assert saved is not None and saved["_private"] == ["password_sealed"]
    assert "password_sealed" not in saved
    assert secret not in caplog.text
    # Saving again with an empty password field keeps the stored one.
    _mail_on(admin_client, password="", sender_name="Клуб")
    again = db.scalar(select(ClubMail).execution_options(populate_existing=True))
    assert again is not None and again.password_sealed == row.password_sealed
    config = config_for(db, seed.club.id, settings=app.state.settings)
    assert config is not None and config.password == secret and secret not in repr(config)


def test_the_normal_gmail_password_is_refused_at_once(admin_client: TestClient) -> None:
    """Not 16 characters: the normal account password (or a typo). Gmail would refuse it
    only at the first letter, so the page says it at the save, and keeps nothing."""
    r = admin_client.post(
        "/admin/club-mail",
        data={"preset": "gmail", "address": "club@example.com", "password": "My-Gmail-Pass-1"},
    )
    assert r.status_code == 422 and "рівно 16 символів" in r.text
    assert "My-Gmail-Pass-1" not in r.text
    assert admin_client.get("/api/v1/notifications/club-mail").json()["has_password"] is False
    # Another provider has its own rules: no length check there.
    _mail_on(admin_client, preset="ukrnet", password="short-pass")
    page = admin_client.get("/admin/club-mail").text
    assert 'href="/help/club-mail#s2"' in page  # "how to create" an app password


def test_club_mail_help_link_points_at_the_app_password_section(admin_client: TestClient) -> None:
    html = admin_client.get("/help/club-mail").text
    assert '<h2 id="s2">Як створити пароль додатка Gmail</h2>' in html


def test_coach_cannot_open_the_mail_settings(
    coach_client: TestClient, admin_client: TestClient
) -> None:
    assert coach_client.get("/admin/club-mail").status_code == 403
    assert coach_client.get("/api/v1/notifications/club-mail").status_code == 403
    r = coach_client.put(
        "/api/v1/notifications/club-mail", json={"address": "x@example.com", "password": "p"}
    )
    assert r.status_code == 403
    assert coach_client.post("/admin/club-mail/test").status_code == 403


def test_environment_wins_and_the_page_is_read_only(
    admin_client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("SCM_NOTIFY_SMTP_HOST", "smtp.server.example")
    monkeypatch.setenv("SCM_NOTIFY_SMTP_FROM", "server@example.com")
    get_notify_settings.cache_clear()
    page = admin_client.get("/admin/club-mail")
    assert "data-club-mail-env" in page.text and "data-club-mail-save" not in page.text
    r = admin_client.put(
        "/api/v1/notifications/club-mail", json={"address": "x@example.com", "password": "p"}
    )
    assert r.status_code == 422
    assert admin_client.get("/api/v1/notifications/club-mail").json()["from_env"] is True


def test_invalid_settings_are_refused(admin_client: TestClient) -> None:
    r = admin_client.post(
        "/admin/club-mail",
        data={"preset": "custom", "host": "bad host", "port": "0", "address": "nope"},
    )
    assert r.status_code == 422
    r = admin_client.put("/api/v1/notifications/club-mail", json={"address": "club@example.com"})
    assert r.status_code == 422 and "password" in r.json()["errors"]


class FakeSMTP:
    instances: list[FakeSMTP] = []

    def __init__(self, fail: Exception | None = None) -> None:
        self.fail = fail
        self.logged_in: tuple[str, str] | None = None
        self.messages: list[EmailMessage] = []
        FakeSMTP.instances.append(self)

    def login(self, user: str, password: str) -> None:
        if isinstance(self.fail, smtplib.SMTPAuthenticationError):
            raise self.fail
        self.logged_in = (user, password)

    def send_message(self, msg: EmailMessage) -> None:
        self.messages.append(msg)

    def quit(self) -> None:
        pass


def test_reminders_use_the_mail_from_the_page(
    admin_client: TestClient, db: Session, seed: Seed, settings: Settings
) -> None:
    _mail_on(admin_client, sender_name="Клуб Тест")
    live = NotifySettings(dry_run=False, _env_file=None)  # type: ignore[call-arg]
    channel = channels_for(db, live, "prod", app_settings=settings)["email"]
    assert isinstance(channel, EmailChannel)
    FakeSMTP.instances.clear()
    channel._factory = lambda _c: FakeSMTP()  # the real SMTP connection, replaced
    res = channel.send(
        OutgoingMessage("d1", seed.club.id, "custom", "parent@example.com", "Нагадування", "Текст")
    )
    assert res.ok, res.error
    smtp = FakeSMTP.instances[-1]
    assert smtp.logged_in == ("club@example.com", APP_PASSWORD.replace(" ", ""))
    assert "club@example.com" in smtp.messages[0]["From"]
    # Another club without its own mail gets nothing from this club's settings.
    res = channel.send(OutgoingMessage("d2", "other-club", "custom", "a@example.com", "T", "B"))
    assert not res.ok and "not configured" in (res.error or "")


def test_test_letter_goes_to_the_admins_own_address(
    admin_client: TestClient, db: Session, seed: Seed
) -> None:
    _mail_on(admin_client)
    r = admin_client.post("/admin/club-mail/test", follow_redirects=False)
    assert r.status_code == 303 and len(TEST_OUTBOX) == 0  # no address of the admin yet
    _set_email(db, seed.admin, "admin@example.com")
    body = admin_client.post("/api/v1/notifications/club-mail/test").json()
    assert body["result"] == "dry_run" and body["recipient"] == "admin@example.com"
    assert body["subject"] == TEST_OUTBOX[-1][1] and body["code"] is None
    assert TEST_OUTBOX[-1][0] == "admin@example.com"


# ---- the account's address: administrator, invitation ---------------------------


def test_admin_sets_an_address_and_api_patch_keeps_it(
    admin_client: TestClient, db: Session, seed: Seed
) -> None:
    r = admin_client.patch(
        f"/api/v1/admin/users/{seed.coach.id}",
        json={
            "display_name": "Coach",
            "role": "coach",
            "is_active": True,
            "email": "C@Example.com",
        },
    )
    assert r.status_code == 200 and r.json()["email"] == "c@example.com"
    r = admin_client.patch(
        f"/api/v1/admin/users/{seed.coach.id}",
        json={"display_name": "Coach Two", "role": "coach", "is_active": True},
    )
    assert r.status_code == 200 and r.json()["email"] == "c@example.com"
    r = admin_client.patch(
        f"/api/v1/admin/users/{seed.coach.id}",
        json={"display_name": "Coach", "role": "coach", "is_active": True, "email": "no"},
    )
    assert r.status_code == 422
    page = admin_client.get(f"/admin/users/{seed.coach.id}")
    assert 'value="c@example.com"' in page.text


def test_only_a_superadmin_changes_a_superadmins_address(
    app: FastAPI, db: Session, seed: Seed
) -> None:
    add_user(db, seed.club, "second", ADMIN_PASSWORD, Role.ADMIN)
    with TestClient(app) as second:
        web_login(second, "second", ADMIN_PASSWORD)
        r = second.patch(
            f"/api/v1/admin/users/{seed.admin.id}",
            json={
                "display_name": "Admin",
                "role": "admin",
                "is_active": True,
                "email": "attacker@example.com",
            },
        )
        # Other administrators do not see the super-administrator at all.
        assert r.status_code == 404
    db.expire_all()
    assert db.get(User, seed.admin.id).email is None  # type: ignore[union-attr]


def test_invited_person_may_give_an_address(
    app: FastAPI, admin_client: TestClient, db: Session
) -> None:
    inv = admin_client.post("/api/v1/admin/invitations", json={"role": "coach"}).json()
    with TestClient(app) as guest:
        data = {
            "csrf_token": page_csrf(guest),
            "display_name": "Новий",
            "username": "newbie",
            "password": "Long-Enough-Pass-2026",
            "password2": "Long-Enough-Pass-2026",
            "email": "not an address",
        }
        r = guest.post(f"/invite/{inv['token']}", data=data, follow_redirects=False)
        assert r.status_code != 303
        data["email"] = "Newbie@Example.com"
        r = guest.post(f"/invite/{inv['token']}", data=data, follow_redirects=False)
        assert r.status_code == 303
    user = db.scalar(select(User).where(User.username == "newbie"))
    assert user is not None and user.email == "newbie@example.com"


# ---- R12: CLI, and the token in the access log -----------------------------------------------


def test_cli_reset_password(
    settings: Settings, db: Session, seed: Seed, capsys: pytest.CaptureFixture[str]
) -> None:
    cli.cmd_reset_password(settings, argparse.Namespace(username="Coach"))
    out = capsys.readouterr().out.strip().splitlines()
    temp = out[-1]
    assert len(temp) >= 12 and "coach" in out[0]
    db.expire_all()
    user = db.get(User, seed.coach.id)
    assert user is not None and user.must_change_password
    entry = db.scalar(
        select(AuditLog).where(AuditLog.action == "password_reset", AuditLog.entity_id == user.id)
    )
    assert entry is not None and entry.actor_name == "cli" and temp not in str(entry.changes)
    with pytest.raises(SystemExit):
        cli.cmd_reset_password(settings, argparse.Namespace(username="nobody"))


def test_reset_token_stays_out_of_the_access_log() -> None:
    record = logging.LogRecord(
        "uvicorn.access",
        logging.INFO,
        "",
        0,
        '%s - "%s %s HTTP/%s" %d',
        ("127.0.0.1:5000", "POST", "/password/reset/SeCrEt-tok_en123", "1.1", 303),
        None,
    )
    assert MaskInviteToken().filter(record) is True
    assert "SeCrEt" not in record.getMessage()
    assert "/password/reset/***" in record.getMessage()


def _live_smtp(monkeypatch: pytest.MonkeyPatch, smtp: FakeSMTP) -> None:
    from app.modules.notifications import mail_settings, outgoing

    live = NotifySettings(dry_run=False, _env_file=None)  # type: ignore[call-arg]
    monkeypatch.setattr(mail_settings, "get_notify_settings", lambda: live)
    monkeypatch.setattr(outgoing, "default_smtp", lambda _c: smtp)


def test_test_letter_shows_recipient_subject_and_that_the_server_accepted_it(
    admin_client: TestClient, db: Session, seed: Seed, monkeypatch: pytest.MonkeyPatch
) -> None:
    from app.core.modules.registry import ModuleAccess
    from app.modules.mail.models import Mailbox

    _mail_on(admin_client)
    _set_email(db, seed.admin, "admin@example.com")
    # The admin's own mailbox of «Електронна пошта» cannot log in: not hidden by a passed test.
    # A disconnected one is no longer the admin's mailbox: not named.
    for address, deleted in (("mine@example.org", None), ("gone@example.org", utcnow())):
        db.add(
            Mailbox(
                club_id=seed.club.id,
                owner_user_id=seed.admin.id,
                display_name="Моя",
                address=address,
                imap_host="imap.test",
                smtp_host="smtp.test",
                username=address,
                status="auth",
                last_error="auth",
                deleted_at=deleted,
            )
        )
    db.commit()
    smtp = FakeSMTP()
    _live_smtp(monkeypatch, smtp)
    r = admin_client.post("/admin/club-mail/test", follow_redirects=False)
    assert r.status_code == 303 and r.headers["location"] == "/admin/club-mail#club-mail-test-h"
    assert "admin@example.com" not in r.headers["set-cookie"]
    _set_email(db, seed.admin, "changed@example.com")
    page = admin_client.get(r.headers["location"]).text
    subject = str(smtp.messages[0]["Subject"])
    assert 'data-club-mail-test-result="accepted"' in page
    assert "admin@example.com" in page and subject in page
    assert "data-test-mailbox-broken" in page and "mine@example.org" in page
    assert "gone@example.org" not in page
    assert 'href="/mail" data-test-open-mail' in page
    [audit] = db.scalars(select(AuditLog).where(AuditLog.action == "mail_club_test")).all()
    assert audit.changes is not None and "accepted" in json.dumps(audit.changes)
    assert "data-club-mail-test-result" not in admin_client.get(r.headers["location"]).text
    assert len(smtp.messages) == 1
    # With «Електронна пошта» switched off the page asks no mailboxes about anything.
    ModuleAccess(db, seed.club.id).set("mail", "*", False)
    db.commit()
    page = admin_client.post("/admin/club-mail/test").text
    assert 'data-club-mail-test-result="accepted"' in page
    assert "data-test-mailbox-broken" not in page and "mine@example.org" not in page


@pytest.mark.parametrize("configured", [False, True])
def test_a_result_in_the_address_is_never_shown(
    configured: bool, admin_client: TestClient, db: Session, seed: Seed
) -> None:
    if configured:
        _mail_on(admin_client)
    _set_email(db, seed.admin, "admin@example.com")
    for result in ("accepted", "dry_run", "error"):
        page = admin_client.get(f"/admin/club-mail?test={result}&code=auth_535").text
        assert "data-club-mail-test-result" not in page
        assert "SMTP 535" not in page and "data-test-subject" not in page


def test_test_letter_refused_login_gives_the_hint_and_the_code_without_server_text(
    admin_client: TestClient, db: Session, seed: Seed, monkeypatch: pytest.MonkeyPatch
) -> None:
    _mail_on(admin_client)
    _set_email(db, seed.admin, "admin@example.com")
    refused = smtplib.SMTPAuthenticationError(535, b"5.7.8 Username and Password not accepted")
    _live_smtp(monkeypatch, FakeSMTP(fail=refused))
    r = admin_client.post("/admin/club-mail/test", follow_redirects=False)
    assert "?" not in r.headers["location"]
    page = admin_client.get("/admin/club-mail?test=accepted").text
    assert 'data-club-mail-test-result="error"' in page
    assert 'data-test-hint="auth"' in page and "SMTP 535" in page
    assert "admin@example.com" in page
    body = admin_client.post("/api/v1/notifications/club-mail/test").json()
    assert (body["result"], body["category"], body["code"]) == ("auth", "auth", "auth_535")
    crafted = admin_client.get("/admin/club-mail?test=error&code=<b>Username</b>").text
    assert "<b>Username" not in crafted and "data-test-hint" not in crafted
    logged = " ".join(f"{a.summary} {a.changes}" for a in db.scalars(select(AuditLog)).all())
    for blob in (page, logged):
        assert "Username and Password" not in blob and APP_PASSWORD not in blob


def test_test_letter_receipt_is_private_to_user_and_club(
    admin_client: TestClient, db: Session, seed: Seed, settings: Settings
) -> None:
    from starlette.requests import Request

    from app.core.context import Actor, ClubContext
    from app.modules.notifications.mail_settings import TEST_COOKIE, ClubMailService, _test_card

    _mail_on(admin_client)
    _set_email(db, seed.admin, "admin@example.com")
    admin_client.post("/admin/club-mail/test", follow_redirects=False)
    request = admin_client.build_request("GET", "/admin/club-mail")
    assert TEST_COOKIE in request.headers["cookie"]
    req = Request({"type": "http", "headers": request.headers.raw})
    for user, club in ((seed.coach.id, seed.club.id), (seed.admin.id, "another-club")):
        ctx = ClubContext(club, Actor(user, "Admin", club, Role.ADMIN))
        assert not _test_card(ClubMailService(db, ctx, settings), req)
    assert 'data-club-mail-test-result="dry_run"' in admin_client.get("/admin/club-mail").text
