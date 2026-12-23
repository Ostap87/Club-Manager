"""A password reset link an administrator sends to the owner of an account (requirement
4.3): to the account's own address only, single use, short life, and refused to everybody
without the power over the account."""

from __future__ import annotations

import json
import logging
from collections.abc import Iterator
from datetime import timedelta
from pathlib import Path
from typing import Any

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import select, text, update
from sqlalchemy.orm import Session

from app.core.auth.reset import PasswordResetService
from app.core.auth.service import hash_token
from app.core.config import Settings
from app.core.db import utcnow
from app.core.models import AuditLog, Club, PasswordReset, PermissionGrant, Role, User, UserClub
from app.modules.notifications.models import ClubMail, NotificationPref
from app.modules.notifications.outgoing import TEST_OUTBOX, ClubMailer
from app.modules.notifications.reset_channel import TEST_TELEGRAM_OUTBOX, TelegramResetChannel
from app.modules.notifications.settings import get_notify_settings
from tests.api.test_password_reset import (
    NEW_PASSWORD,
    PUBLIC,
    _forgot,
    _links,
    _login,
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
    web_login,
)

ADDRESS = "coach@example.com"
PROBLEM = "admin.users.reset_link.problem."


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
    TEST_TELEGRAM_OUTBOX.clear()
    get_notify_settings.cache_clear()
    yield
    TEST_OUTBOX.clear()
    TEST_TELEGRAM_OUTBOX.clear()
    get_notify_settings.cache_clear()


@pytest.fixture
def ready(admin_client: TestClient, db: Session, seed: Seed) -> TestClient:
    """The super-administrator; the club's mail is on, the coach has an address."""
    _mail_on(admin_client)
    _set_email(db, seed.coach, ADDRESS)
    return admin_client


@pytest.fixture
def deputy(app: FastAPI, db: Session, seed: Seed, ready: TestClient) -> Iterator[TestClient]:
    """An ordinary administrator of the club."""
    add_user(db, seed.club, "deputy", ADMIN_PASSWORD, Role.ADMIN)
    with TestClient(app) as c:
        web_login(c, "deputy", ADMIN_PASSWORD)
        yield c


def _send(client: TestClient, user_id: str) -> Any:
    return client.post(f"/api/v1/admin/users/{user_id}/reset-link")


def _send_web(client: TestClient, user_id: str) -> Any:
    return client.post(f"/admin/users/{user_id}/reset-link", follow_redirects=False)


def _user(db: Session, username: str) -> User:
    user = db.scalar(select(User).where(User.username == username))
    assert user is not None
    return user


def _nothing_made(db: Session) -> None:
    assert not TEST_OUTBOX and not TEST_TELEGRAM_OUTBOX
    assert db.scalar(select(PasswordReset)) is None


# ---- the link --------------------------------------------------------------------------


def test_link_goes_to_the_owner_and_works_once(
    app: FastAPI, deputy: TestClient, db: Session, seed: Seed
) -> None:
    r = _send(deputy, seed.coach.id)
    assert r.status_code == 200 and r.json() == {"sent": ["email"], "failed": []}
    [(to, subject, body)] = TEST_OUTBOX
    assert to == ADDRESS and seed.club.name in subject and "30 хв" in body
    [token] = _links(body)
    with TestClient(app) as guest:
        page = guest.get(f"/password/reset/{token}")
        assert page.status_code == 200 and page.headers["referrer-policy"] == "no-referrer"
        # Until the owner uses it nothing changes.
        assert _login(guest, "coach", COACH_PASSWORD).status_code == 200
        assert _reset(guest, token).status_code == 303
        assert _reset(guest, token, "Another-Pass-2027x").status_code == 400
    assert _login(TestClient(app), "coach", COACH_PASSWORD).status_code == 400
    assert _login(TestClient(app), "coach", NEW_PASSWORD).status_code == 200


def test_sessions_end_only_after_the_change_and_two_step_stays(
    app: FastAPI, deputy: TestClient, db: Session, seed: Seed
) -> None:
    with TestClient(app) as phone:
        web_login(phone, "coach", COACH_PASSWORD)
        db.execute(text('UPDATE "user" SET totp_enabled = 1 WHERE id = :i'), {"i": seed.coach.id})
        db.commit()
        assert _send(deputy, seed.coach.id).status_code == 200
        assert phone.get("/api/v1/auth/me").status_code == 200
        [token] = _links(TEST_OUTBOX[-1][2])
        with TestClient(app) as guest:
            assert _reset(guest, token).status_code == 303
        assert phone.get("/api/v1/auth/me").status_code == 401
    with TestClient(app) as guest:
        r = _login(guest, "coach", NEW_PASSWORD)
        assert r.status_code == 200 and r.json()["two_factor_required"] is True


def test_newer_link_replaces_the_older_whoever_asked(
    app: FastAPI, deputy: TestClient, db: Session, seed: Seed
) -> None:
    with TestClient(app) as guest:
        _forgot(guest, "coach")
        _send(deputy, seed.coach.id)
        _send(deputy, seed.coach.id)
        own, first, second = (_links(m[2])[0] for m in TEST_OUTBOX)
        for old in (own, first):
            assert _reset(guest, old).status_code == 400
        db.execute(
            update(PasswordReset)
            .where(PasswordReset.cancelled_at.is_(None))
            .values(expires_at=utcnow() - timedelta(seconds=1))
        )
        db.commit()
        assert _reset(guest, second).status_code == 400  # expired


def test_link_is_nowhere_but_in_the_letter(
    deputy: TestClient, db: Session, seed: Seed, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.DEBUG)
    api = _send(deputy, seed.coach.id)
    web = _send_web(deputy, seed.coach.id)
    tokens = [_links(m[2])[0] for m in TEST_OUTBOX]
    assert len(tokens) == 2
    pages = (
        deputy.get(f"/admin/users/{seed.coach.id}").text + deputy.get("/api/v1/admin/users").text
    )
    rows = list(db.scalars(select(AuditLog)))
    log = json.dumps([[r.action, r.summary, r.changes] for r in rows], default=str)
    stored = {r.token_hash for r in db.scalars(select(PasswordReset))}
    assert stored == {hash_token(t) for t in tokens}
    for token in tokens:
        for place in (api.text, str(web.headers), pages, log, caplog.text):
            assert token not in place
            assert hash_token(token) not in place


def test_change_log_names_the_administrator(deputy: TestClient, db: Session, seed: Seed) -> None:
    _send(deputy, seed.coach.id)
    [entry] = db.scalars(select(AuditLog).where(AuditLog.action == "password_reset_link"))
    assert entry.actor_id == _user(db, "deputy").id and entry.club_id == seed.club.id
    assert (entry.entity_type, entry.entity_id) == ("user", seed.coach.id)
    assert entry.changes is None and entry.summary is None


# ---- who is refused ----------------------------------------------------------------------


def test_another_administrator_and_a_coach_with_the_powers_are_refused(
    deputy: TestClient, ready: TestClient, db: Session, seed: Seed
) -> None:
    other = add_user(db, seed.club, "other", ADMIN_PASSWORD, Role.ADMIN)
    _set_email(db, other, "other@example.com")
    r = ready.put(f"/api/v1/admin/admin-rights/people/{seed.coach.id}", json={"enabled": True})
    assert r.status_code == 204
    for user in (other, seed.coach):
        assert _send(deputy, user.id).status_code == 403
        assert _send_web(deputy, user.id).status_code == 403
        assert "data-reset-link" not in deputy.get(f"/admin/users/{user.id}").text
    _nothing_made(db)
    # The super-administrator may; an administrator may for himself.
    assert _send(ready, other.id).status_code == 200
    me = _user(db, "deputy")
    _set_email(db, me, "deputy@example.com")
    assert _send(deputy, me.id).status_code == 200
    assert [m[0] for m in TEST_OUTBOX] == ["other@example.com", "deputy@example.com"]


def test_the_superadmin_and_another_clubs_account_are_not_found(
    deputy: TestClient, ready: TestClient, db: Session, seed: Seed
) -> None:
    _set_email(db, seed.admin, "admin@example.com")
    club_b = Club(name="Club B", slug="club-b")
    db.add(club_b)
    db.commit()
    stranger = add_user(db, club_b, "stranger", COACH_PASSWORD, Role.COACH)
    _set_email(db, stranger, "stranger@example.com")
    for user_id in (seed.admin.id, stranger.id, "unknown"):
        assert _send(deputy, user_id).status_code == 404
        assert _send_web(deputy, user_id).status_code == 404
    assert _send(ready, stranger.id).status_code == 404
    _nothing_made(db)


def test_without_the_right_nobody_sends(
    app: FastAPI, deputy: TestClient, db: Session, seed: Seed
) -> None:
    parent = add_user(db, seed.club, "parent", COACH_PASSWORD, Role.ATHLETE)
    _set_email(db, parent, "parent@example.com")
    for name in ("coach", "parent"):
        with TestClient(app) as c:
            web_login(c, name, COACH_PASSWORD)
            for target in (parent.id, seed.coach.id):
                assert _send(c, target).status_code == 403
                assert _send_web(c, target).status_code == 403
    with TestClient(app) as guest:
        assert _send(guest, seed.coach.id).status_code in (401, 403)
    # An administrator whose "Users" is only for reading.
    db.add(
        PermissionGrant(
            club_id=seed.club.id,
            user_id=_user(db, "deputy").id,
            resource="admin.users",
            level="read",
        )
    )
    db.commit()
    assert _send(deputy, parent.id).status_code == 403
    assert "data-reset-link" not in deputy.get(f"/admin/users/{parent.id}").text
    _nothing_made(db)


def test_request_without_the_csrf_token_is_refused(
    deputy: TestClient, db: Session, seed: Seed
) -> None:
    del deputy.headers["X-CSRF-Token"]
    assert _send(deputy, seed.coach.id).status_code == 403
    assert _send_web(deputy, seed.coach.id).status_code == 403
    _nothing_made(db)


def test_parents_account_gets_a_link(deputy: TestClient, db: Session, seed: Seed) -> None:
    parent = add_user(db, seed.club, "parent", COACH_PASSWORD, Role.ATHLETE)
    _set_email(db, parent, "parent@example.com")
    assert _send(deputy, parent.id).status_code == 200
    assert TEST_OUTBOX[-1][0] == "parent@example.com"


# ---- when it cannot be sent ----------------------------------------------------------------


def _refused_for(client: TestClient, user_id: str, problem: str) -> str:
    r = _send(client, user_id)
    assert r.status_code == 422 and r.json()["detail"]["errors"] == {"_": PROBLEM + problem}
    web = _send_web(client, user_id)
    assert web.status_code == 303 and PROBLEM + problem in web.headers["set-cookie"]
    page = client.get(f"/admin/users/{user_id}").text
    assert "data-reset-link-problem" in page
    assert f'action="/admin/users/{user_id}/reset-link"' not in page
    return page


def test_reasons_are_named_and_the_temporary_password_stays(
    app: FastAPI, admin_client: TestClient, db: Session, seed: Seed
) -> None:
    coach = seed.coach.id
    _set_email(db, seed.coach, ADDRESS)
    temporary = f'action="/admin/users/{coach}/password"'
    page = _refused_for(admin_client, coach, "no_mail")
    assert temporary in page and 'href="/admin/club-mail" class="btn' in page
    _mail_on(admin_client)
    _set_email(db, seed.coach, None)
    assert temporary in _refused_for(admin_client, coach, "no_address")
    _set_email(db, seed.coach, ADDRESS)
    db.execute(text('UPDATE "user" SET is_active = 0 WHERE id = :i'), {"i": coach})
    db.commit()
    _refused_for(admin_client, coach, "inactive")
    db.execute(text('UPDATE "user" SET is_active = 1 WHERE id = :i'), {"i": coach})
    db.commit()
    assert admin_client.delete(f"/api/v1/admin/users/{coach}").status_code == 204
    _refused_for(admin_client, coach, "deleted")
    assert admin_client.post(f"/api/v1/admin/users/{coach}/restore").status_code == 204
    app.state.settings.public_url = None
    _refused_for(admin_client, coach, "no_public_url")
    _nothing_made(db)


def test_a_refused_letter_is_said(
    app: FastAPI,
    ready: TestClient,
    db: Session,
    seed: Seed,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A link nobody got neither works nor uses up the person's hourly limit."""
    with monkeypatch.context() as m:
        seen: list[str] = []

        def refuse(*args: Any, **_kw: Any) -> bool:
            seen.append(args[-1])
            return False

        m.setattr(ClubMailer, "send", refuse)
        for _ in range(3):
            r = _send(ready, seed.coach.id)
            assert r.status_code == 502 and r.json()["detail"] == "admin.users.reset_link.failed"
        web = _send_web(ready, seed.coach.id)
        assert "error:admin.users.reset_link.failed;" in web.headers["set-cookie"]
        with TestClient(app) as guest:
            assert _reset(guest, _links(seen[-1])[0]).status_code == 400
    actions = list(db.scalars(select(AuditLog.action).where(AuditLog.entity_id == seed.coach.id)))
    assert actions.count("password_reset_link_failed") == 4
    assert _send(ready, seed.coach.id).status_code == 200
    # The administrator's own limit counts the failures too.
    sources = [row.ip for row in db.scalars(select(PasswordReset))]
    assert sources == [f"admin:{seed.admin.id}"] * 5


def test_link_goes_to_an_address_changed_at_the_last_moment(
    ready: TestClient, db: Session, seed: Seed, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The address changes after the request read the account and before it makes the
    link: the new link must not go to the old address."""
    lock = PasswordResetService._lock

    def changed_meanwhile(self: PasswordResetService, user: User) -> None:
        assert user.email == ADDRESS
        _set_email(db, seed.coach, "new@example.com")
        lock(self, user)

    monkeypatch.setattr(PasswordResetService, "_lock", changed_meanwhile)
    assert _send(ready, seed.coach.id).status_code == 200
    assert [m[0] for m in TEST_OUTBOX] == ["new@example.com"]


def test_ones_own_page_offers_what_it_has(
    ready: TestClient, db: Session, seed: Seed, monkeypatch: pytest.MonkeyPatch
) -> None:
    _set_email(db, seed.admin, "admin@example.com")
    with monkeypatch.context() as m:
        m.setattr(ClubMailer, "send", lambda *a, **k: False)
        web = _send_web(ready, seed.admin.id)
        assert "admin.users.reset_link.failed_own" in web.headers["set-cookie"]
    for _ in range(3):
        assert _send(ready, seed.admin.id).status_code == 200
    web = _send_web(ready, seed.admin.id)
    assert "admin.users.reset_link.limit_own" in web.headers["set-cookie"]


def test_link_dies_with_the_address_it_went_to(
    app: FastAPI, deputy: TestClient, seed: Seed
) -> None:
    _send(deputy, seed.coach.id)
    body = {"display_name": "Coach", "is_active": True, "email": "new@example.com"}
    assert deputy.patch(f"/api/v1/admin/users/{seed.coach.id}", json=body).status_code == 200
    with TestClient(app) as guest:
        assert _reset(guest, _links(TEST_OUTBOX[0][2])[0]).status_code == 400


def test_telegram_gets_the_same_link(
    ready: TestClient, db: Session, seed: Seed, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("SCM_NOTIFY_TELEGRAM_BOT_TOKEN", "123:test-token")
    get_notify_settings.cache_clear()
    db.add(NotificationPref(user_id=seed.coach.id, telegram_chat_id="424242"))
    db.commit()
    assert _send(ready, seed.coach.id).json() == {"sent": ["email", "telegram"], "failed": []}
    assert _links(TEST_TELEGRAM_OUTBOX[0][1]) == _links(TEST_OUTBOX[0][2])
    # Without an address Telegram alone is enough.
    _set_email(db, seed.coach, None)
    assert _send(ready, seed.coach.id).json() == {"sent": ["telegram"], "failed": []}
    # The mail server refuses: the administrator hears it although Telegram worked.
    _set_email(db, seed.coach, ADDRESS)
    monkeypatch.setattr(ClubMailer, "send", lambda *a, **k: False)
    web = _send_web(ready, seed.coach.id)
    assert "warning:admin.users.reset_link.sent_no_mail" in web.headers["set-cookie"]
    db.execute(update(PasswordReset).values(created_at=utcnow() - timedelta(hours=2)))
    db.commit()
    monkeypatch.setattr(TelegramResetChannel, "send", lambda *a, **k: False)
    assert _send(ready, seed.coach.id).status_code == 502
    monkeypatch.setattr(ClubMailer, "send", lambda *a, **k: True)
    assert _send(ready, seed.coach.id).json() == {"sent": ["email"], "failed": ["telegram"]}
    web = _send_web(ready, seed.coach.id)
    assert "warning:admin.users.reset_link.sent_mail_only" in web.headers["set-cookie"]


def test_letter_goes_from_the_administrators_club(
    app: FastAPI, ready: TestClient, db: Session, seed: Seed
) -> None:
    """A person of two clubs: the club that asked sends, not the oldest one; without mail
    of its own it uses the mail of the person's other club and is still the one named."""
    club_b = Club(name="Club B", slug="club-b")
    db.add(club_b)
    db.flush()
    db.add(UserClub(user_id=seed.coach.id, club_id=club_b.id, role=Role.COACH.value))
    add_user(db, club_b, "boss-b", ADMIN_PASSWORD, Role.ADMIN)
    with TestClient(app) as boss:
        web_login(boss, "boss-b", ADMIN_PASSWORD)
        assert _send(boss, seed.coach.id).status_code == 200
        _to, subject, body = TEST_OUTBOX[-1]
        assert seed.club.name in subject and "«Club B»" in body
        entry = db.scalar(select(AuditLog).where(AuditLog.action == "password_reset_link"))
        assert entry is not None and entry.club_id == club_b.id
        mail = db.scalar(select(ClubMail))  # the second club gets its own, saved the same way
        assert mail is not None
        same = ("preset", "host", "port", "security", "password_sealed", "password_length")
        db.add(
            ClubMail(
                club_id=club_b.id,
                address="b@example.com",
                **{name: getattr(mail, name) for name in same},
            )
        )
        db.commit()
        assert _send(boss, seed.coach.id).status_code == 200
        assert "Club B" in TEST_OUTBOX[-1][1]


# ---- limits --------------------------------------------------------------------------------


def test_limit_per_account_keeps_the_last_link(
    app: FastAPI, deputy: TestClient, db: Session, seed: Seed
) -> None:
    for _ in range(3):
        assert _send(deputy, seed.coach.id).status_code == 200
    r = _send(deputy, seed.coach.id)
    assert r.status_code == 429 and r.json()["detail"] == "admin.users.reset_link.limit"
    web = _send_web(deputy, seed.coach.id)
    assert "error:admin.users.reset_link.limit" in web.headers["set-cookie"]
    assert len(TEST_OUTBOX) == 3
    with TestClient(app) as guest:
        assert _reset(guest, _links(TEST_OUTBOX[-1][2])[0]).status_code == 303


def test_limit_per_administrator_does_not_use_up_the_networks(
    app: FastAPI, deputy: TestClient, ready: TestClient, db: Session, seed: Seed
) -> None:
    people = [add_user(db, seed.club, f"p{i}", COACH_PASSWORD, Role.ATHLETE) for i in range(11)]
    for p in people:
        _set_email(db, p, f"{p.username}@example.com")
    assert [_send(deputy, p.id).status_code for p in people] == [200] * 10 + [429]
    assert len(TEST_OUTBOX) == 10
    # Another administrator, and a person of the club on the same network, still can.
    assert _send(ready, people[10].id).status_code == 200
    with TestClient(app) as guest:
        _forgot(guest, "coach")
    assert TEST_OUTBOX[-1][0] == ADDRESS


# ---- which club's mail carries it, and new powers ----------------------------------------


@pytest.mark.parametrize("here", ["coach", "admin", "powers"])
def test_an_administrators_link_goes_by_the_mail_of_a_club_they_administer(
    app: FastAPI, ready: TestClient, db: Session, seed: Seed, here: str
) -> None:
    """The first club has mail, the second one has none."""
    other = Club(name="Second Club", slug="second-club")
    db.add(other)
    db.flush()
    person = add_user(db, other, "person", ADMIN_PASSWORD, Role.ADMIN)
    db.add(
        UserClub(
            user_id=person.id,
            club_id=seed.club.id,
            role=(Role.ADMIN if here == "admin" else Role.COACH).value,
            admin_rights=here == "powers",
        )
    )
    db.commit()
    _set_email(db, person, "person@example.com")
    with TestClient(app) as anyone:
        _forgot(anyone, "person")
    assert len(TEST_OUTBOX) == (0 if here == "coach" else 1)
    if here == "coach":
        _refused_for(ready, person.id, "no_mail")
    # Without the powers anywhere the first club with mail writes, as to anybody.
    TEST_OUTBOX.clear()
    for club in (seed.club.id, other.id):
        membership = db.get(UserClub, (person.id, club))
        assert membership is not None
        membership.set_club_role("coach")
        membership.admin_rights = False
    db.commit()
    assert _send(ready, person.id).status_code == 200
    assert len(TEST_OUTBOX) == 1


@pytest.mark.parametrize("gain", ["role", "powers"])
def test_new_powers_begin_with_a_new_sign_in(
    app: FastAPI, ready: TestClient, db: Session, seed: Seed, gain: str
) -> None:
    coach = seed.coach.id
    with TestClient(app) as phone:
        web_login(phone, seed.coach.username, COACH_PASSWORD)
        assert phone.get("/api/v1/auth/me").status_code == 200
        assert _send(ready, coach).status_code == 200
        [token] = _links(TEST_OUTBOX[-1][2])
        if gain == "role":
            body = {"display_name": "Coach", "role": "admin", "is_active": True}
            r = ready.patch(f"/api/v1/admin/users/{coach}", json=body)
        else:
            r = ready.put(f"/api/v1/admin/admin-rights/people/{coach}", json={"enabled": True})
        assert r.status_code in (200, 204), r.text
        assert phone.get("/api/v1/auth/me").status_code == 401
        assert "data-reset-invalid" in phone.get(f"/password/reset/{token}").text
