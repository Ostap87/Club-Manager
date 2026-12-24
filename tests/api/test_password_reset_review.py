"""Password reset (B24), the lead's review: a link asked for before a credential change
stops working, the stored mail password never goes to another server, the right club
sends the letter, the user form saves all or nothing, and the smaller points."""

from __future__ import annotations

import argparse
import smtplib
import sqlite3
from collections.abc import Callable, Iterator
from datetime import timedelta
from pathlib import Path
from typing import Any

import pytest
from alembic import command
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import Session

from app import cli
from app.core import migrate
from app.core.auth.reset import PasswordResetService
from app.core.config import Settings
from app.core.db import utcnow
from app.core.models import AuditLog, Club, LoginAttempt, PasswordReset, Role, User, UserClub
from app.modules.notifications.models import ClubMail
from app.modules.notifications.outgoing import TEST_OUTBOX, SmtpConfig, send_mail
from app.modules.notifications.settings import get_notify_settings
from tests.api.test_password_reset import (
    NEW_PASSWORD,
    PUBLIC,
    _forgot,
    _links,
    _mail_on,
    _reset,
    _set_email,
)
from tests.conftest import (
    ADMIN_PASSWORD,
    COACH_PASSWORD,
    Seed,
    add_user,
    make_settings,
    page_csrf,
    web_login,
)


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


def _ask(app: FastAPI, who: str = "coach") -> str:
    """A link for the account, asked for by somebody who is not signed in."""
    before = len(TEST_OUTBOX)
    with TestClient(app) as guest:
        assert _forgot(guest, who).status_code == 200
    assert len(TEST_OUTBOX) == before + 1
    (token,) = _links(TEST_OUTBOX[-1][2])
    return token


def _works(app: FastAPI, token: str) -> bool:
    with TestClient(app) as guest:
        return "data-reset-invalid" not in guest.get(f"/password/reset/{token}").text


# ---- 1: an open link does not survive another credential change -------------------------


def _own_email(app: FastAPI, _settings: Settings, seed: Seed) -> None:
    with TestClient(app) as c:
        web_login(c, "coach", COACH_PASSWORD)
        r = c.put(
            "/api/v1/auth/email",
            json={"current_password": COACH_PASSWORD, "email": "new@example.com"},
        )
        assert r.status_code == 200, r.text


def _own_password(app: FastAPI, _settings: Settings, seed: Seed) -> None:
    with TestClient(app) as c:
        web_login(c, "coach", COACH_PASSWORD)
        r = c.post(
            "/api/v1/auth/password",
            json={"current_password": COACH_PASSWORD, "new_password": NEW_PASSWORD},
        )
        assert r.status_code == 204, r.text


def _admin(app: FastAPI) -> TestClient:
    c = TestClient(app)
    c.__enter__()
    web_login(c, "admin", ADMIN_PASSWORD)
    return c


def _admin_email(app: FastAPI, _settings: Settings, seed: Seed) -> None:
    with _admin(app) as c:
        r = c.patch(
            f"/api/v1/admin/users/{seed.coach.id}",
            json={"display_name": "Coach", "role": "coach", "is_active": True, "email": "x@e.com"},
        )
        assert r.status_code == 200, r.text


def _admin_password(app: FastAPI, _settings: Settings, seed: Seed) -> None:
    with _admin(app) as c:
        r = c.post(
            f"/api/v1/admin/users/{seed.coach.id}/password",
            json={"password": "Lelek-Chaika-2027"},
        )
        assert r.status_code == 204, r.text


def _cli_password(app: FastAPI, _settings: Settings, seed: Seed) -> None:
    cli.cmd_reset_password(app.state.settings, argparse.Namespace(username="coach"))


def _deactivate(app: FastAPI, _settings: Settings, seed: Seed) -> None:
    with _admin(app) as c:
        r = c.patch(
            f"/api/v1/admin/users/{seed.coach.id}",
            json={"display_name": "Coach", "role": "coach", "is_active": False},
        )
        assert r.status_code == 200, r.text


def _delete(app: FastAPI, _settings: Settings, seed: Seed) -> None:
    with _admin(app) as c:
        assert c.delete(f"/api/v1/admin/users/{seed.coach.id}").status_code == 204


CHANGES: dict[str, Callable[[FastAPI, Settings, Seed], None]] = {
    "own address": _own_email,
    "own password": _own_password,
    "address by an administrator": _admin_email,
    "temporary password by an administrator": _admin_password,
    "temporary password from the command line": _cli_password,
    "account deactivated": _deactivate,
    "account deleted": _delete,
}


@pytest.mark.parametrize("change", list(CHANGES))
def test_a_link_asked_before_a_credential_change_stops_working(
    change: str,
    app: FastAPI,
    admin_client: TestClient,
    db: Session,
    seed: Seed,
    settings: Settings,
    capsys: pytest.CaptureFixture[str],
) -> None:
    _mail_on(admin_client)
    _set_email(db, seed.coach, "coach@example.com")
    token = _ask(app)
    assert _works(app, token)
    CHANGES[change](app, settings, seed)
    capsys.readouterr()  # the command line prints the temporary password
    db.expire_all()
    row = db.scalar(select(PasswordReset).where(PasswordReset.user_id == seed.coach.id))
    assert row is not None and row.cancelled_at is not None
    assert not _works(app, token)
    with TestClient(app) as guest:
        r = _reset(guest, token, "Override-Attempt-2027")
        assert r.status_code == 400 and "data-reset-invalid" in r.text


# ---- 2 and 7: the club's mail password ------------------------------------------------------


def _saved(db: Session, club_id: str) -> ClubMail:
    db.expire_all()
    row = db.scalar(select(ClubMail).where(ClubMail.club_id == club_id))
    assert row is not None
    return row


CUSTOM = {
    "preset": "custom",
    "host": "mail.club.example",
    "port": 587,
    "security": "starttls",
    "address": "club@example.com",
    "username": "club@example.com",
}


@pytest.mark.parametrize(
    "change",
    [
        {"host": "attacker.example"},
        {"port": 2525},
        {"security": "ssl"},
        {"username": "someone-else"},
    ],
)
def test_the_stored_password_never_goes_to_another_server(
    change: dict[str, Any], admin_client: TestClient, db: Session, seed: Seed
) -> None:
    r = admin_client.put(
        "/api/v1/notifications/club-mail", json={**CUSTOM, "password": "secret-app-pw"}
    )
    assert r.status_code == 200, r.text
    sealed = _saved(db, seed.club.id).password_sealed
    r = admin_client.put("/api/v1/notifications/club-mail", json={**CUSTOM, **change})
    assert r.status_code == 422
    assert r.json()["errors"] == {"password": "notifications.mail.error.password_again"}
    row = _saved(db, seed.club.id)
    assert (row.host, row.port, row.security, row.username) == (
        "mail.club.example",
        587,
        "starttls",
        "club@example.com",
    )
    assert row.password_sealed == sealed
    # The same destination without the password still saves and keeps it.
    r = admin_client.put("/api/v1/notifications/club-mail", json={**CUSTOM, "sender_name": "Клуб"})
    assert r.status_code == 200, r.text
    assert _saved(db, seed.club.id).password_sealed == sealed
    # With the password typed again the change is accepted.
    r = admin_client.put(
        "/api/v1/notifications/club-mail", json={**CUSTOM, **change, "password": "secret-2"}
    )
    assert r.status_code == 200, r.text


def test_the_page_asks_for_the_password_again(admin_client: TestClient) -> None:
    _mail_on(admin_client)
    r = admin_client.post(
        "/admin/club-mail",
        data={**{k: str(v) for k, v in CUSTOM.items()}, "host": "attacker.example"},
    )
    assert r.status_code == 422 and "введіть пароль ще раз" in r.text


def test_a_local_server_without_a_password(
    admin_client: TestClient, db: Session, seed: Seed
) -> None:
    _mail_on(admin_client)  # Gmail, with a password
    local = {**CUSTOM, "host": "localhost", "port": 25, "security": "none", "username": ""}
    r = admin_client.put("/api/v1/notifications/club-mail", json=local)
    assert r.status_code == 200, r.text
    row = _saved(db, seed.club.id)
    assert row.security == "none" and row.password_sealed is None  # the old one is gone
    # Encryption on and no password: refused as before.
    r = admin_client.put(
        "/api/v1/notifications/club-mail", json={**local, "security": "starttls", "port": 587}
    )
    assert r.status_code == 422
    assert r.json()["errors"] == {"password": "notifications.mail.error.password"}


class _Relay:
    def __init__(self) -> None:
        self.logged_in = False
        self.sent = 0

    def login(self, *_: str) -> None:
        self.logged_in = True
        raise smtplib.SMTPNotSupportedError("AUTH not supported")

    def send_message(self, *_: Any) -> None:
        self.sent += 1

    def quit(self) -> None:
        pass


def test_no_login_without_a_password() -> None:
    relay = _Relay()
    config = SmtpConfig(
        host="localhost",
        port=25,
        security="none",
        sender="club@example.com",
        username="club@example.com",
        password=None,
        timeout=5,
    )
    assert send_mail(config, "a@example.com", "S", "T", factory=lambda _c: relay) is None
    assert relay.sent == 1 and not relay.logged_in


# ---- 3: a person in several clubs ---------------------------------------------------------


def test_the_letter_comes_from_the_club_whose_mail_is_set_up(
    app: FastAPI, admin_client: TestClient, db: Session, seed: Seed
) -> None:
    older = Club(name="Older Club", slug="older", created_at=utcnow() - timedelta(days=400))
    db.add(older)
    db.flush()
    # Member of the older club first (no mail there), then of the club with mail.
    both = add_user(db, older, "twoclubs", COACH_PASSWORD, Role.COACH)
    db.add(UserClub(user_id=both.id, club_id=seed.club.id, role=Role.COACH.value))
    db.commit()
    _set_email(db, both, "two@example.com")
    _mail_on(admin_client)
    token = _ask(app, "twoclubs")
    to, subject, body = TEST_OUTBOX[-1]
    assert to == "two@example.com" and seed.club.name in subject and "Older" not in body
    entry = db.scalar(
        select(AuditLog).where(
            AuditLog.action == "password_reset_requested", AuditLog.entity_id == both.id
        )
    )
    assert entry is not None and entry.club_id == seed.club.id
    with TestClient(app) as guest:
        assert _reset(guest, token).status_code == 303
    assert seed.club.name in TEST_OUTBOX[-1][1]
    done = db.scalar(
        select(AuditLog).where(
            AuditLog.action == "password_reset_by_link", AuditLog.entity_id == both.id
        )
    )
    assert done is not None and done.club_id == seed.club.id


# ---- 4: the user form saves all or nothing ------------------------------------------------


def test_a_bad_address_saves_nothing(admin_client: TestClient, db: Session, seed: Seed) -> None:
    r = admin_client.patch(
        f"/api/v1/admin/users/{seed.coach.id}",
        json={"display_name": "Coach", "role": "admin", "is_active": True, "email": "nope"},
    )
    assert r.status_code == 422
    r = admin_client.post(
        f"/admin/users/{seed.coach.id}",
        data={
            "display_name": "Renamed",
            "role": "admin",
            "is_active": "true",
            "email": "nope",
            "email_field": "1",
        },
    )
    assert r.status_code == 400
    db.expire_all()
    membership = db.get(UserClub, (seed.coach.id, seed.club.id))
    assert membership is not None and membership.role == Role.COACH.value
    assert db.get(User, seed.coach.id).display_name == "Coach"  # type: ignore[union-attr]


def test_the_web_form_without_an_address_keeps_it(
    admin_client: TestClient, db: Session, seed: Seed
) -> None:
    _set_email(db, seed.coach, "coach@example.com")
    r = admin_client.post(
        f"/admin/users/{seed.coach.id}",
        data={"display_name": "Coach", "role": "coach", "is_active": "true"},
        follow_redirects=False,
    )
    assert r.status_code == 303
    db.expire_all()
    assert db.get(User, seed.coach.id).email == "coach@example.com"  # type: ignore[union-attr]
    # An empty field is still how an administrator removes the address.
    r = admin_client.post(
        f"/admin/users/{seed.coach.id}",
        data={
            "display_name": "Coach",
            "role": "coach",
            "is_active": "true",
            "email": "",
            "email_field": "1",
        },
        follow_redirects=False,
    )
    assert r.status_code == 303
    db.expire_all()
    assert db.get(User, seed.coach.id).email is None  # type: ignore[union-attr]


def test_the_superadmin_guard_through_the_web_form(app: FastAPI, db: Session, seed: Seed) -> None:
    _set_email(db, seed.admin, "boss@example.com")
    add_user(db, seed.club, "second", ADMIN_PASSWORD, Role.ADMIN)
    with TestClient(app) as second:
        web_login(second, "second", ADMIN_PASSWORD)
        r = second.post(
            f"/admin/users/{seed.admin.id}",
            data={
                "display_name": "Admin",
                "role": "admin",
                "is_active": "true",
                "email": "attacker@example.com",
                "email_field": "1",
            },
        )
        # Other administrators do not see the super-administrator at all.
        assert r.status_code == 404
    db.expire_all()
    assert db.get(User, seed.admin.id).email == "boss@example.com"  # type: ignore[union-attr]


# ---- 5: only a real address goes into a letter ---------------------------------------------


def test_only_an_ip_address_is_written_into_a_letter(
    app: FastAPI, admin_client: TestClient, db: Session, seed: Seed
) -> None:
    _mail_on(admin_client)
    _set_email(db, seed.coach, "coach@example.com")
    with TestClient(app, client=("203.0.113.7", 50000)) as guest:
        assert _forgot(guest, "coach").status_code == 200
    assert "203.0.113.7" in TEST_OUTBOX[-1][2]
    # What a client could put into X-Forwarded-For behind an appending proxy.
    text = "evil.example/login"
    with TestClient(app, client=(text, 50000)) as guest:
        assert _forgot(guest, "coach").status_code == 200
    body = TEST_OUTBOX[-1][2]
    assert text not in body and "—" in body
    # An IPv6 address may carry a "scope", which is free text too.
    scoped = "fe80::1%Call the club at evil.example"
    with TestClient(app, client=(scoped, 50000)) as guest:
        assert _forgot(guest, "coach").status_code == 200
    body = TEST_OUTBOX[-1][2]
    assert "evil.example" not in body and "fe80" not in body and "—" in body


def test_both_addresses_are_told_through_the_club_that_has_mail(
    app: FastAPI, admin_client: TestClient, db: Session, seed: Seed
) -> None:
    """An administrator of a club without mail changes the address of somebody who is
    also in a club with mail: both addresses must still hear about it."""
    older = Club(name="Older Club", slug="older", created_at=utcnow() - timedelta(days=400))
    db.add(older)
    db.flush()
    boss = add_user(db, older, "olderboss", ADMIN_PASSWORD, Role.ADMIN)
    both = add_user(db, older, "twoclubs", COACH_PASSWORD, Role.COACH)
    db.add(UserClub(user_id=both.id, club_id=seed.club.id, role=Role.COACH.value))
    db.commit()
    _set_email(db, both, "old@example.com")
    _mail_on(admin_client)  # the mail of the seed club only
    assert boss.id
    with TestClient(app) as c:
        web_login(c, "olderboss", ADMIN_PASSWORD)
        before = len(TEST_OUTBOX)
        r = c.patch(
            f"/api/v1/admin/users/{both.id}",
            json={
                "display_name": "Two",
                "role": "coach",
                "is_active": True,
                "email": "new@example.com",
            },
        )
        assert r.status_code == 200, r.text
    sent = list(TEST_OUTBOX)[before:]
    assert [to for to, _subject, _body in sent] == ["old@example.com", "new@example.com"]
    assert seed.club.name in sent[0][1]
    # The person's own change, signed in to the club without mail, tells both too.
    with TestClient(app) as c:
        web_login(c, "twoclubs", COACH_PASSWORD)
        before = len(TEST_OUTBOX)
        r = c.put(
            "/api/v1/auth/email",
            json={"email": "newer@example.com", "current_password": COACH_PASSWORD},
        )
        assert r.status_code in (200, 204), r.text
    sent = list(TEST_OUTBOX)[before:]
    assert [to for to, _subject, _body in sent] == ["new@example.com", "newer@example.com"]


# ---- 6: downgrade and upgrade again on SQLite ----------------------------------------------


def test_core_0009_downgrade_then_upgrade(tmp_path: Path) -> None:
    fresh = make_settings(tmp_path)
    fresh.ensure_dirs()
    cfg = migrate.alembic_config(fresh)
    cfg.attributes["no_logging"] = True
    command.upgrade(cfg, "core_0009")
    command.downgrade(cfg, "core_0008")
    with sqlite3.connect(tmp_path / "scm.db") as c:
        cols = {r[1] for r in c.execute('PRAGMA table_info("user")')}
        assert "email" not in cols
    command.upgrade(cfg, "core_0009")
    with sqlite3.connect(tmp_path / "scm.db") as c:
        cols = {r[1] for r in c.execute('PRAGMA table_info("user")')}
        assert "email" in cols


# ---- 9: the command line also ends the lockout ----------------------------------------------


def test_cli_reset_password_ends_the_lockout(
    settings: Settings,
    db: Session,
    seed: Seed,
    capsys: pytest.CaptureFixture[str],
) -> None:
    for _ in range(3):
        db.add(LoginAttempt(username="admin", ip="198.51.100.1", success=False))
    db.add(LoginAttempt(username="coach", ip="198.51.100.1", success=False))
    db.commit()
    cli.cmd_reset_password(settings, argparse.Namespace(username="admin"))
    capsys.readouterr()
    db.expire_all()
    left = list(db.scalars(select(LoginAttempt.username).where(LoginAttempt.success.is_(False))))
    assert left == ["coach"]


# ---- the tests the review found missing -------------------------------------------------------


def test_one_link_used_twice_at_the_same_moment(
    app: FastAPI,
    admin_client: TestClient,
    db: Session,
    seed: Seed,
    settings: Settings,
) -> None:
    """Both requests pass the lookup before either claims the link: the conditional
    UPDATE lets exactly one of them set a password."""
    _mail_on(admin_client)
    _set_email(db, seed.coach, "coach@example.com")
    token = _ask(app)
    bind = db.get_bind()
    first, second = Session(bind), Session(bind)
    try:
        a, b = PasswordResetService(first, settings), PasswordResetService(second, settings)
        found_a, found_b = a.lookup(token), b.lookup(token)
        assert found_a is not None and found_b is not None
        a.lookup = lambda _t: found_a  # type: ignore[method-assign]
        b.lookup = lambda _t: found_b  # type: ignore[method-assign]
        errors_a, _ = a.complete(token, "First-Runner-2027", "First-Runner-2027", "127.0.0.1")
        errors_b, _ = b.complete(token, "Second-Loser-2027", "Second-Loser-2027", "127.0.0.1")
    finally:
        first.close()
        second.close()
    assert errors_a == [] and errors_b == ["auth.reset.invalid"]
    with TestClient(app) as c:
        assert (
            c.post(
                "/api/v1/auth/login", json={"username": "coach", "password": "First-Runner-2027"}
            ).status_code
            == 200
        )


def test_the_reset_page_is_private(
    app: FastAPI, admin_client: TestClient, db: Session, seed: Seed
) -> None:
    _mail_on(admin_client)
    _set_email(db, seed.coach, "coach@example.com")
    token = _ask(app)
    with TestClient(app) as guest:
        for r in (
            guest.get(f"/password/reset/{token}"),
            guest.get("/password/reset/not-a-real-token"),
            guest.post(
                f"/password/reset/{token}",
                data={
                    "new_password": "short",
                    "confirm_password": "short",
                    "csrf_token": page_csrf(guest),
                },
            ),
        ):
            assert r.headers["cache-control"] == "no-store"
            assert r.headers["referrer-policy"] == "no-referrer"
