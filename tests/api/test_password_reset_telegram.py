"""Password reset link in Telegram (owner decision Q1): e-mail is the minimum recovery
channel, Telegram is added when the person linked a chat. No SMS. The core reaches the
chat only through the ``core.reset_channel`` extension point."""

from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.auth.reset_channels import RESET_CHANNEL_EXTENSION_POINT
from app.core.config import Settings
from app.core.models import AuditLog, PasswordReset, Role, User
from app.core.modules.registry import registry
from app.modules.notifications import delivery
from app.modules.notifications.channels import TelegramChannel
from app.modules.notifications.models import NotificationPref
from app.modules.notifications.outgoing import TEST_OUTBOX
from app.modules.notifications.reset_channel import TEST_TELEGRAM_OUTBOX
from app.modules.notifications.settings import get_notify_settings
from tests.api.conftest_b import disable_module
from tests.api.test_notifications import FakeBot, _live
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
    page_csrf,
)

CHAT = "424242"


@pytest.fixture
def settings(tmp_path: Path, template_db: Path) -> Settings:
    import shutil

    data_dir = tmp_path / "data"
    data_dir.mkdir()
    shutil.copy(template_db, data_dir / "scm.db")
    return make_settings(data_dir, public_url=PUBLIC)


@pytest.fixture(autouse=True)
def _bot(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    monkeypatch.setenv("SCM_NOTIFY_TELEGRAM_BOT_TOKEN", "123:test-token")
    TEST_OUTBOX.clear()
    TEST_TELEGRAM_OUTBOX.clear()
    get_notify_settings.cache_clear()
    yield
    TEST_OUTBOX.clear()
    TEST_TELEGRAM_OUTBOX.clear()
    get_notify_settings.cache_clear()


def _link_chat(db: Session, user_id: str, chat: str = CHAT) -> None:
    pref = db.scalar(select(NotificationPref).where(NotificationPref.user_id == user_id))
    if pref is None:
        db.add(NotificationPref(user_id=user_id, telegram_chat_id=chat))
    else:
        pref.telegram_chat_id = chat
    db.commit()


def _api_forgot(client: TestClient, identifier: str) -> Any:
    return client.post("/api/v1/auth/password/forgot", json={"identifier": identifier})


def test_notifications_contributes_the_telegram_channel(app: FastAPI) -> None:
    keys = [c.key for _m, c in registry.extensions(RESET_CHANNEL_EXTENSION_POINT)]
    assert keys == ["telegram"]


def test_link_goes_to_mail_and_telegram_and_works_once(
    app: FastAPI, admin_client: TestClient, db: Session, seed: Seed
) -> None:
    _mail_on(admin_client)
    _set_email(db, seed.coach, "coach@example.com")
    _link_chat(db, seed.coach.id)
    with TestClient(app) as guest:
        assert _forgot(guest, "coach").status_code == 200
    assert len(TEST_OUTBOX) == 1 and len(TEST_TELEGRAM_OUTBOX) == 1
    chat, text = TEST_TELEGRAM_OUTBOX[0]
    assert chat == CHAT and "coach" in text
    mail_links, tg_links = _links(TEST_OUTBOX[0][2]), _links(text)
    assert len(tg_links) == 1 and tg_links == mail_links  # one token, every channel
    with TestClient(app) as guest:
        assert _reset(guest, tg_links[0]).status_code == 303
        again = _reset(guest, tg_links[0], NEW_PASSWORD + "-2")
        assert again.status_code == 400 and "data-reset-invalid" in again.text
        assert _login(guest, "coach", NEW_PASSWORD).status_code == 200


def test_telegram_alone_is_enough_without_club_mail_or_address(
    app: FastAPI, db: Session, seed: Seed
) -> None:
    _link_chat(db, seed.coach.id)
    with TestClient(app) as guest:
        assert "data-forgot-link" in guest.get("/login").text
        assert _api_forgot(guest, "coach").status_code == 202
    assert len(TEST_OUTBOX) == 0 and len(TEST_TELEGRAM_OUTBOX) == 1
    token = _links(TEST_TELEGRAM_OUTBOX[0][1])[0]
    with TestClient(app) as guest:
        assert _reset(guest, token).status_code == 303
        assert _login(guest, "coach", NEW_PASSWORD).status_code == 200


def test_without_a_bot_a_linked_chat_gets_nothing(
    app: FastAPI, db: Session, seed: Seed, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv("SCM_NOTIFY_TELEGRAM_BOT_TOKEN")
    get_notify_settings.cache_clear()
    _link_chat(db, seed.coach.id)
    with TestClient(app) as guest:
        assert "data-forgot-link" not in guest.get("/login").text
        assert _api_forgot(guest, "coach").status_code == 404
    assert not TEST_TELEGRAM_OUTBOX


def test_no_enumeration_across_channels(
    app: FastAPI, admin_client: TestClient, db: Session, seed: Seed
) -> None:
    _mail_on(admin_client)
    _link_chat(db, seed.coach.id)
    add_user(db, seed.club, "plain", COACH_PASSWORD, Role.COACH)  # no address, no chat
    answers = []
    with TestClient(app) as guest:
        for who in ("coach", "plain", "nobody", "nobody@example.com"):
            r = _api_forgot(guest, who)
            answers.append((r.status_code, r.json()))
            page = _forgot(guest, who)
            assert page.status_code == 200 and "data-reset-sent" in page.text
    assert len(set(map(repr, answers))) == 1
    # Only the account with a channel got something; "plain" and the unknown did not.
    assert [c for c, _t in TEST_TELEGRAM_OUTBOX] == [CHAT, CHAT]
    assert not TEST_OUTBOX


def test_per_account_limit_is_shared_by_the_channels(
    app: FastAPI, admin_client: TestClient, db: Session, seed: Seed, settings: Settings
) -> None:
    _mail_on(admin_client)
    _set_email(db, seed.coach, "coach@example.com")
    _link_chat(db, seed.coach.id)
    limit = settings.password_reset_per_account
    with TestClient(app) as guest:
        for _ in range(limit + 2):
            assert _api_forgot(guest, "coach").status_code == 202
    assert len(TEST_OUTBOX) == limit and len(TEST_TELEGRAM_OUTBOX) == limit
    rows = db.scalars(select(PasswordReset).where(PasswordReset.user_id == seed.coach.id))
    assert len(list(rows)) == limit
    # Each new link replaced the previous one: only the latest works.
    tokens = [_links(t)[0] for _c, t in TEST_TELEGRAM_OUTBOX]
    with TestClient(app) as guest:
        assert _reset(guest, tokens[0]).status_code == 400
        assert _reset(guest, tokens[-1]).status_code == 303


def test_real_sender_gets_the_text_without_link_preview(
    app: FastAPI, db: Session, seed: Seed, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("SCM_NOTIFY_DRY_RUN", "false")
    get_notify_settings.cache_clear()
    sent: list[tuple[str, str, bool]] = []

    def fake_send(self: TelegramChannel, chat_id: str, text: str, *, preview: bool = True) -> bool:
        sent.append((chat_id, text, preview))
        return True

    monkeypatch.setattr(TelegramChannel, "send_plain", fake_send)
    _link_chat(db, seed.coach.id)
    with TestClient(app) as guest:
        assert _api_forgot(guest, "coach").status_code == 202
    assert len(sent) == 1
    chat, text, preview = sent[0]
    assert chat == CHAT and preview is False and len(_links(text)) == 1
    assert not TEST_TELEGRAM_OUTBOX  # not a dry run


def test_a_failing_sender_does_not_break_the_answer(
    app: FastAPI, db: Session, seed: Seed, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("SCM_NOTIFY_DRY_RUN", "false")
    get_notify_settings.cache_clear()

    def broken(self: TelegramChannel, chat_id: str, text: str, *, preview: bool = True) -> bool:
        raise RuntimeError("network down")

    monkeypatch.setattr(TelegramChannel, "send_plain", broken)
    _link_chat(db, seed.coach.id)
    with TestClient(app) as guest:
        assert _api_forgot(guest, "coach").status_code == 202


# ---- the hint on the account page -----------------------------------------------------


def test_password_page_warns_without_any_channel(
    admin_client: TestClient, coach_client: TestClient, db: Session, seed: Seed
) -> None:
    page = coach_client.get("/account/password").text
    assert "data-recovery-none" in page and "data-recovery-channels" not in page
    assert "не вказано пошту й не підключено Telegram" in page
    assert "data-recovery-send" not in page

    _link_chat(db, seed.coach.id)
    page = coach_client.get("/account/password").text
    assert "data-recovery-none" not in page and "data-recovery-channels" in page
    assert "data-recovery-no-email" in page  # e-mail stays the minimum
    assert "data-recovery-send" in page  # a link can go to Telegram

    _set_email(db, seed.coach, "coach@example.com")
    page = coach_client.get("/account/password").text
    assert "data-recovery-no-email" not in page and "data-recovery-channels" in page


# ---- e-mail is required for a new administrator ----------------------------------------


def test_new_admin_needs_an_address_coach_does_not(admin_client: TestClient, db: Session) -> None:
    base = {"display_name": "Новий", "password": "Long-Enough-Pass-2026"}
    r = admin_client.post(
        "/api/v1/admin/users", json={**base, "username": "boss2", "role": "admin"}
    )
    assert r.status_code == 422 and "email" in r.json()["detail"]["errors"]
    r = admin_client.post(
        "/api/v1/admin/users",
        json={**base, "username": "boss2", "role": "admin", "email": "not an address"},
    )
    assert r.status_code == 422
    assert r.json()["detail"]["errors"]["email"] == "auth.email.invalid"
    r = admin_client.post(
        "/api/v1/admin/users",
        json={**base, "username": "boss2", "role": "admin", "email": "Boss2@Club.example"},
    )
    assert r.status_code == 201, r.text
    r = admin_client.post(
        "/api/v1/admin/users", json={**base, "username": "coach2", "role": "coach"}
    )
    assert r.status_code == 201, r.text

    page = admin_client.post(
        "/admin/users", data={**base, "username": "boss3", "role": "admin", "email": ""}
    )
    assert page.status_code == 400 and "без неї адміністратор" in page.text
    emails = dict(db.execute(select(User.username, User.email)).all())
    assert emails["boss2"] == "boss2@club.example" and emails["coach2"] is None
    assert "boss3" not in emails


def test_promoting_to_admin_needs_an_address(
    admin_client: TestClient, db: Session, seed: Seed
) -> None:
    url = f"/api/v1/admin/users/{seed.coach.id}"
    body = {"display_name": "Coach", "role": "admin", "is_active": True}
    r = admin_client.patch(url, json=body)
    assert r.status_code == 422
    assert r.json()["detail"]["errors"]["email"] == "admin.users.error.email_required"
    assert admin_client.patch(url, json={**body, "email": ""}).status_code == 422
    db.expire_all()
    assert db.get(User, seed.coach.id).memberships[0].role == Role.COACH.value  # type: ignore[union-attr]
    address = "coach@example.com"
    r = admin_client.patch(url, json={**body, "email": address, "confirmed_email": address})
    assert r.status_code == 200, r.text


def test_an_admin_address_can_be_replaced_not_removed(
    admin_client: TestClient, db: Session, seed: Seed
) -> None:
    _set_email(db, seed.coach, "coach@example.com")
    url = f"/api/v1/admin/users/{seed.coach.id}"
    body = {"display_name": "Coach", "role": "admin", "is_active": True}
    confirmed = {**body, "confirmed_email": "coach@example.com"}
    assert admin_client.patch(url, json=confirmed).status_code == 200  # now an administrator
    r = admin_client.patch(url, json={**body, "email": ""})
    assert r.status_code == 422
    assert r.json()["detail"]["errors"]["email"] == "admin.users.error.email_required"
    r = admin_client.patch(url, json={**body, "email": "new@example.com"})
    assert r.status_code == 200 and r.json()["email"] == "new@example.com"
    # A coach's address may still be removed.
    body["role"] = "coach"
    assert admin_client.patch(url, json={**body, "email": ""}).status_code == 200

    # The administrator's own address: replaced, not removed (self-service).
    _set_email(db, seed.admin, "admin@example.com")
    own = {"current_password": ADMIN_PASSWORD}
    r = admin_client.put("/api/v1/auth/email", json={**own, "email": ""})
    assert r.status_code == 400
    assert r.json()["errors"] == {"email": "auth.email.required_admin"}
    r = admin_client.put("/api/v1/auth/email", json={**own, "email": "boss@example.com"})
    assert r.status_code == 200 and r.json() == {"email": "boss@example.com"}


# ---- review fixes: group chats, linking notice, confirmation, module off -----------------


def test_reset_link_never_goes_to_a_group_chat(app: FastAPI, db: Session, seed: Seed) -> None:
    _link_chat(db, seed.coach.id, "-100123456")
    with TestClient(app) as guest:
        assert _api_forgot(guest, "coach").status_code == 202
    assert not TEST_TELEGRAM_OUTBOX


def test_no_telegram_reset_when_notifications_are_off_for_the_club(
    app: FastAPI, admin_client: TestClient, db: Session, seed: Seed
) -> None:
    _link_chat(db, seed.coach.id)
    disable_module(admin_client, "notifications")
    with TestClient(app) as guest:
        assert "data-forgot-link" not in guest.get("/login").text
        assert _api_forgot(guest, "coach").status_code == 404
    assert not TEST_TELEGRAM_OUTBOX and not TEST_OUTBOX


def test_password_changed_notice_goes_to_telegram_too(
    app: FastAPI, admin_client: TestClient, db: Session, seed: Seed
) -> None:
    _mail_on(admin_client)
    _set_email(db, seed.coach, "coach@example.com")
    _link_chat(db, seed.coach.id)
    with TestClient(app) as guest:
        assert _api_forgot(guest, "coach").status_code == 202
        token = _links(TEST_TELEGRAM_OUTBOX[0][1])[0]
        assert _reset(guest, token).status_code == 303
    assert len(TEST_OUTBOX) == 2 and len(TEST_TELEGRAM_OUTBOX) == 2
    chat, text = TEST_TELEGRAM_OUTBOX[1]
    assert chat == CHAT and "змінено" in text and not _links(text)
    assert TEST_OUTBOX[1][2] == text  # the same words as the confirmation letter
    actions = set(db.scalars(select(AuditLog.action).where(AuditLog.entity_id == seed.coach.id)))
    assert "password_reset_by_link" in actions and "password_reset_by_email" not in actions


def test_linking_telegram_is_told_to_the_address(
    app: FastAPI,
    admin_client: TestClient,
    coach_client: TestClient,
    db: Session,
    seed: Seed,
    settings: Settings,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr("app.core.config.get_settings", lambda: settings)
    _mail_on(admin_client)
    _set_email(db, seed.coach, "coach@example.com")
    db.expire_all()  # the poll reads the account through this session
    code = coach_client.post(
        "/api/v1/notifications/telegram/link", json={"current_password": COACH_PASSWORD}
    ).json()["code"]
    bot = FakeBot()
    chat = {"id": int(CHAT), "type": "private"}
    bot.updates = [{"update_id": 1, "message": {"chat": chat, "text": f"/start {code}"}}]
    assert delivery.telegram_poll(db, _live(telegram_bot_token="1:x"), bot.channel()) == 1
    assert len(TEST_OUTBOX) == 1
    to, subject, body = TEST_OUTBOX[0]
    assert to == "coach@example.com" and "Telegram" in subject
    assert "«coach»" in body and CHAT not in body  # the chat id never leaves the module


def test_linking_without_an_address_sends_no_letter(
    app: FastAPI,
    admin_client: TestClient,
    coach_client: TestClient,
    db: Session,
    settings: Settings,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr("app.core.config.get_settings", lambda: settings)
    _mail_on(admin_client)
    code = coach_client.post(
        "/api/v1/notifications/telegram/link", json={"current_password": COACH_PASSWORD}
    ).json()["code"]
    bot = FakeBot()
    chat = {"id": int(CHAT), "type": "private"}
    bot.updates = [{"update_id": 1, "message": {"chat": chat, "text": f"/start {code}"}}]
    assert delivery.telegram_poll(db, _live(telegram_bot_token="1:x"), bot.channel()) == 1
    assert not TEST_OUTBOX


LINK = "/api/v1/notifications/telegram/link"


def test_a_link_code_needs_the_current_password(coach_client: TestClient, db: Session) -> None:
    assert coach_client.post(LINK).status_code == 422  # no password at all
    for wrong in ("", "not-the-password"):
        r = coach_client.post(LINK, json={"current_password": wrong})
        assert r.status_code == 400
        assert r.json()["errors"] == {"current_password": "auth.password.current_wrong"}
    assert db.scalar(select(NotificationPref.link_code)) is None
    r = coach_client.post(LINK, json={"current_password": COACH_PASSWORD})
    assert r.status_code == 200 and r.json()["code"]


def test_the_link_form_asks_for_the_password(coach_client: TestClient, db: Session) -> None:
    page = coach_client.get("/me/notifications")
    assert 'name="current_password"' in page.text
    token = page_csrf(coach_client, "/me/notifications")
    r = coach_client.post(
        "/me/notifications/telegram",
        data={"csrf_token": token, "current_password": "wrong"},
        follow_redirects=False,
    )
    assert r.status_code == 422 and "Поточний пароль невірний" in r.text
    assert db.scalar(select(NotificationPref.link_code)) is None
    r = coach_client.post(
        "/me/notifications/telegram",
        data={"csrf_token": token, "current_password": COACH_PASSWORD},
        follow_redirects=False,
    )
    assert r.status_code == 303
    db.expire_all()
    assert db.scalar(select(NotificationPref.link_code))


def _outstanding_token(app: FastAPI) -> str:
    TEST_TELEGRAM_OUTBOX.clear()
    with TestClient(app) as guest:
        assert _api_forgot(guest, "coach").status_code == 202
    return _links(TEST_TELEGRAM_OUTBOX[-1][1])[0]


def _token_works(app: FastAPI, token: str) -> bool:
    with TestClient(app) as guest:
        r = guest.post(
            "/api/v1/auth/password/reset", json={"token": token, "new_password": NEW_PASSWORD}
        )
    return r.status_code == 204


def test_unlinking_the_chat_cancels_the_links_sent_there(
    app: FastAPI, coach_client: TestClient, db: Session, seed: Seed
) -> None:
    _link_chat(db, seed.coach.id)
    token = _outstanding_token(app)
    assert coach_client.delete(LINK).status_code == 200
    assert not _token_works(app, token)


def test_linking_another_chat_cancels_the_links_sent_to_the_old_one(
    app: FastAPI, coach_client: TestClient, db: Session, seed: Seed
) -> None:
    _link_chat(db, seed.coach.id)
    token = _outstanding_token(app)
    code = coach_client.post(LINK, json={"current_password": COACH_PASSWORD}).json()["code"]
    bot = FakeBot()
    chat = {"id": 515151, "type": "private"}
    bot.updates = [{"update_id": 1, "message": {"chat": chat, "text": f"/start {code}"}}]
    assert delivery.telegram_poll(db, _live(telegram_bot_token="1:x"), bot.channel()) == 1
    assert not _token_works(app, token)
    assert _token_works(app, _outstanding_token(app))  # the new chat's link works
