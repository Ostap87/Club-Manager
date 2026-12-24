"""A person gets the administrator's role or powers: what opened the account before stops
working, the address is confirmed, and a new password comes by a link."""

from __future__ import annotations

import contextlib
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import Session
from sqlalchemy.orm.attributes import set_committed_value

from app.core.admin.service import CONFIRM_ADDRESS, UserAdminService
from app.core.auth.reset_router import change_email
from app.core.auth.service import AuthService
from app.core.auth.twofactor import TwoFactorError, TwoFactorService
from app.core.config import Settings
from app.core.context import Actor
from app.core.db import get_db
from app.core.errors import NotAuthenticated, ValidationFailed
from app.core.models import AuditLog, Role, User, UserClub, UserSession
from app.core.rbac.service import PermissionDenied
from app.modules.notifications.models import NotificationPref
from app.modules.notifications.outgoing import TEST_OUTBOX, ClubMailer
from app.modules.notifications.settings import get_notify_settings
from tests.api.test_password_reset import (
    NEW_PASSWORD,
    PUBLIC,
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
    web_login,
)

ADDRESS = "coach@example.com"
WAYS = ["role", "powers"]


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


@pytest.fixture
def ready(admin_client: TestClient, db: Session, seed: Seed) -> TestClient:
    _mail_on(admin_client)
    _set_email(db, seed.coach, ADDRESS)
    return admin_client


def _api(client: TestClient, user_id: str, way: str, confirmed: str | None = ADDRESS) -> Any:
    more = {} if confirmed is None else {"confirmed_email": confirmed}
    if way == "powers":
        url = f"/api/v1/admin/admin-rights/people/{user_id}"
        return client.put(url, json={"enabled": True, **more})
    body = {"display_name": "Coach", "role": "admin", "is_active": True}
    return client.patch(f"/api/v1/admin/users/{user_id}", json={**body, **more})


def _web(client: TestClient, user_id: str, way: str, confirmed: bool = True) -> Any:
    if way == "powers":
        data = {"enabled": "true"} | ({"confirmed_email": ADDRESS} if confirmed else {})
        url = f"/admin/admin-rights/people/{user_id}"
    else:
        data = {"display_name": "Coach", "role": "admin", "is_active": "true"}
        data |= {"email": ADDRESS, "email_field": "1"}
        data |= {"email_confirmed": "true"} if confirmed else {}
        url = f"/admin/users/{user_id}"
    return client.post(url, data=data, follow_redirects=False)


def _login(client: TestClient, username: str, password: str) -> Any:
    client.cookies.clear()
    body = {"username": username, "password": password}
    return client.post("/api/v1/auth/login", json=body)


def _tier(db: Session, user_id: str) -> Role | None:
    db.expire_all()
    user = db.get(User, user_id)
    assert user is not None
    return user.memberships[0].tier


@pytest.mark.parametrize("way", WAYS)
def test_everything_that_opened_the_account_before_stops(
    app: FastAPI, ready: TestClient, db: Session, seed: Seed, way: str
) -> None:
    coach = seed.coach.id
    pref = NotificationPref(user_id=coach, telegram_chat_id="424242", link_code="ABCD1234")
    pref.channels, pref.email = ["in_app", "telegram", "email"], "before@example.com"
    db.add(pref)
    seed.coach.totp_enabled = True
    db.commit()
    assert ready.post(f"/api/v1/admin/users/{coach}/reset-link").status_code == 200
    [old_link] = _links(TEST_OUTBOX[-1][2])
    with TestClient(app) as phone:
        assert _login(phone, "coach", COACH_PASSWORD).status_code == 200
        assert _api(ready, coach, way).status_code in (200, 204)
        assert _tier(db, coach) == Role.ADMIN
        assert phone.get("/login/2fa", follow_redirects=False).status_code == 303
        assert _login(phone, "coach", COACH_PASSWORD).status_code == 400
        assert _reset(phone, old_link).status_code == 400
        user = db.get(User, coach)
        assert user is not None and user.must_change_password and user.totp_enabled
        db.refresh(pref)
        assert pref.telegram_chat_id is None and pref.link_code is None and pref.email is None
        assert pref.channels == ["in_app"]
        entry = db.scalars(select(AuditLog).where(AuditLog.action == "sign_in_renewed")).one()
        assert (entry.entity_id, entry.actor_id) == (coach, seed.admin.id)
        # The person's own way in: a link, a new password, the two-step sign-in as before.
        assert ready.post(f"/api/v1/admin/users/{coach}/reset-link").json()["sent"] == ["email"]
        [link] = _links(TEST_OUTBOX[-1][2])
        assert _reset(phone, link).status_code == 303
        r = _login(phone, "coach", NEW_PASSWORD)
        assert r.status_code == 200 and r.json()["two_factor_required"] is True


@pytest.mark.parametrize("way", WAYS)
def test_the_address_must_be_confirmed(
    app: FastAPI, ready: TestClient, db: Session, seed: Seed, way: str
) -> None:
    coach = seed.coach.id
    for confirmed in (None, "", "other@example.com", "nonsense"):
        r = _api(ready, coach, way, confirmed)
        assert r.status_code == 422
        assert r.json()["detail"]["errors"] == {"confirmed_email": CONFIRM_ADDRESS}
    r = _web(ready, coach, way, confirmed=False)
    if way == "role":
        assert r.status_code == 400 and "confirmed_email-error" in r.text
        assert '<option value="admin" selected' in r.text  # the choice is kept
    else:
        assert f"error:{CONFIRM_ADDRESS}" in r.headers["set-cookie"]
    assert _tier(db, coach) == Role.COACH and not TEST_OUTBOX
    with TestClient(app) as phone:
        assert _login(phone, "coach", COACH_PASSWORD).status_code == 200


def test_a_typed_address_stays_in_the_form(ready: TestClient, seed: Seed) -> None:
    data = {"display_name": "New Name", "role": "admin", "is_active": "true"}
    data |= {"email": "typed@example.com", "email_field": "1"}
    page = ready.post(f"/admin/users/{seed.coach.id}", data=data)
    assert page.status_code == 400
    assert 'value="typed@example.com"' in page.text and 'value="New Name"' in page.text
    assert not TEST_OUTBOX


@pytest.mark.parametrize("way", WAYS)
def test_the_page_sends_the_link_at_once(
    app: FastAPI, ready: TestClient, db: Session, seed: Seed, way: str
) -> None:
    page = ready.get(f"/admin/users/{seed.coach.id}").text
    assert "data-new-admin" in page and f'name="confirmed_email" value="{ADDRESS}"' in page
    r = _web(ready, seed.coach.id, way)
    assert r.status_code == 303 and r.headers["location"] == f"/admin/users/{seed.coach.id}"
    assert "success:admin.users.new_admin.sent" in r.headers["set-cookie"]
    [letter] = TEST_OUTBOX
    assert letter[0] == ADDRESS
    with TestClient(app) as phone:
        assert _reset(phone, _links(letter[2])[0]).status_code == 303
        assert _login(phone, "coach", NEW_PASSWORD).status_code == 200


@pytest.mark.parametrize("way", WAYS)
def test_nobody_is_locked_out_when_the_link_cannot_be_sent(
    app: FastAPI,
    ready: TestClient,
    db: Session,
    seed: Seed,
    monkeypatch: pytest.MonkeyPatch,
    way: str,
) -> None:
    monkeypatch.setattr(ClubMailer, "send", lambda *a, **k: False)
    r = _web(ready, seed.coach.id, way)
    assert r.status_code == 303
    assert "warning:admin.users.new_admin.not_sent" in r.headers["set-cookie"]
    url = f"/api/v1/admin/users/{seed.coach.id}/password"
    assert ready.post(url, json={"password": NEW_PASSWORD}).status_code == 204
    with TestClient(app) as phone:
        assert _login(phone, "coach", NEW_PASSWORD).status_code == 200


def test_powers_without_an_address(admin_client: TestClient, db: Session, seed: Seed) -> None:
    """Nothing to confirm; the page asks for a temporary password."""
    page = admin_client.get(f"/admin/users/{seed.coach.id}").text
    assert 'name="confirmed_email"' not in page
    data = {"enabled": "true"}
    url = f"/admin/admin-rights/people/{seed.coach.id}"
    r = admin_client.post(url, data=data, follow_redirects=False)
    assert "warning:admin.users.new_admin.not_sent" in r.headers["set-cookie"]
    assert _tier(db, seed.coach.id) == Role.ADMIN


def test_an_administrator_already_keeps_the_password(
    app: FastAPI, ready: TestClient, db: Session, seed: Seed
) -> None:
    """Of another club, or a coach with the powers who becomes an administrator, and any
    other change of an administrator."""
    from app.core.models import Club

    other = Club(name="Second Club", slug="second-club")
    db.add(other)
    db.flush()
    person = add_user(db, other, "person", ADMIN_PASSWORD, Role.ADMIN)
    db.add(UserClub(user_id=person.id, club_id=seed.club.id, role=Role.COACH.value))
    db.commit()
    assert "data-new-admin" not in ready.get(f"/admin/users/{person.id}").text
    assert _api(ready, person.id, "powers", None).status_code == 204
    _set_email(db, person, "person@example.com")
    assert _api(ready, person.id, "role", None).status_code == 200
    assert _api(ready, person.id, "role", None).status_code == 200  # a change of the name
    with TestClient(app) as phone:
        web_login(phone, "person", ADMIN_PASSWORD)
    assert db.scalar(select(AuditLog).where(AuditLog.action == "sign_in_renewed")) is None


def test_other_role_changes_keep_the_password(
    app: FastAPI, ready: TestClient, db: Session, seed: Seed
) -> None:
    body = {"display_name": "Coach", "role": "head_coach", "is_active": True}
    r = ready.patch(f"/api/v1/admin/users/{seed.coach.id}", json=body)
    assert r.status_code == 200, r.text
    with TestClient(app) as phone:
        assert _login(phone, "coach", COACH_PASSWORD).status_code == 200


@pytest.mark.parametrize("way", WAYS)
def test_an_unfinished_two_step_setup_starts_again(
    ready: TestClient, db: Session, seed: Seed, way: str
) -> None:
    seed.coach.totp_secret, seed.coach.totp_last_step = "stored-before", 5
    db.commit()
    assert _api(ready, seed.coach.id, way).status_code in (200, 204)
    db.refresh(seed.coach)
    assert seed.coach.totp_secret is None and seed.coach.totp_last_step is None


# ---- two requests at the same moment -------------------------------------------------------


@pytest.fixture
def late(app: FastAPI, seed: Seed) -> Iterator[Session]:
    """The session of a request that read the account before the change and goes on after."""
    with get_db().session() as session:
        user = session.get(User, seed.coach.id)
        assert user is not None and user.memberships[0].tier == Role.COACH
        yield session


def _late_user(late: Session, seed: Seed) -> User:
    user = late.get(User, seed.coach.id)
    assert user is not None
    return user


def test_a_request_begun_before_does_not_undo_the_change(
    app: FastAPI, ready: TestClient, db: Session, seed: Seed, late: Session
) -> None:
    settings = app.state.settings
    user = _late_user(late, seed)
    began_with = user.password_hash
    assert _api(ready, seed.coach.id, "role").status_code == 200
    db.expire_all()
    fresh = db.get(User, seed.coach.id)
    assert fresh is not None
    renewed = fresh.password_hash
    actor = Actor("someone-else", "Someone", seed.club.id, Role.ADMIN)
    service = UserAdminService(late, actor, settings)
    for change in (
        lambda: service.reset_password(user.id, NEW_PASSWORD),
        lambda: service.set_email(user.id, "late@example.com"),
        lambda: service.soft_delete(user.id),
        lambda: service.send_reset_link(user.id),
    ):
        with pytest.raises(PermissionDenied):
            change()
        late.rollback()
    auth = AuthService(late, settings)
    for step in (
        lambda: auth.change_password(user, COACH_PASSWORD, NEW_PASSWORD, keep_session=None),
        lambda: change_email(
            late, settings, user, seed.club.id, COACH_PASSWORD, "late@example.com", "127.0.0.1"
        ),
        lambda: auth.create_session(user, seed.club.id, "127.0.0.1"),
        lambda: TwoFactorService(late, settings).setup_info(user),
        lambda: TwoFactorService(late, settings).confirm(user, "123456"),
    ):
        # What the late request still has in memory.
        set_committed_value(user, "password_hash", began_with)
        with pytest.raises(NotAuthenticated):
            step()
    db.expire_all()
    assert fresh.password_hash == renewed and fresh.email == ADDRESS
    assert fresh.totp_secret is None and fresh.deleted_at is None


def test_an_address_changed_after_the_page_was_opened_is_not_confirmed(
    app: FastAPI, ready: TestClient, db: Session, seed: Seed, late: Session
) -> None:
    _late_user(late, seed)
    _set_email(db, seed.coach, "changed@example.com")
    actor = Actor(seed.admin.id, "Admin", seed.club.id, Role.ADMIN, is_superadmin=True)
    with pytest.raises(ValidationFailed) as refused:
        UserAdminService(late, actor, app.state.settings).update(
            seed.coach.id,
            display_name="Coach",
            role="admin",
            is_active=True,
            confirmed_email=ADDRESS,
        )
    assert refused.value.errors == {"confirmed_email": CONFIRM_ADDRESS}


def test_a_refusal_lets_the_account_go_at_once(
    app: FastAPI, ready: TestClient, db: Session, seed: Seed, late: Session
) -> None:
    """The refused request is still open while another one writes."""
    settings = app.state.settings
    user = _late_user(late, seed)
    auth = AuthService(late, settings)
    actor = Actor(seed.admin.id, "Admin", seed.club.id, Role.ADMIN, is_superadmin=True)
    service = UserAdminService(late, actor, settings)
    refusals = (
        lambda: auth.change_password(user, "wrong", NEW_PASSWORD, keep_session=None),
        lambda: change_email(
            late, settings, user, seed.club.id, "wrong", "x@example.com", "127.0.0.1"
        ),
        lambda: auth.change_password(
            user, "wrong", NEW_PASSWORD, keep_session=None, ip="127.0.0.1"
        ),
        lambda: TwoFactorService(late, settings).disable(user, "wrong", "000000", "127.0.0.1"),
        lambda: TwoFactorService(late, settings).confirm(user, "000000"),
        lambda: service.reset_password(user.id, "short"),
        lambda: service.set_email(user.id, "nonsense"),
    )
    for number, refused in enumerate(refusals):
        with contextlib.suppress(ValidationFailed, TwoFactorError):
            refused()
        raw = late.connection().connection.dbapi_connection
        assert raw is not None and not raw.in_transaction, number
        _set_email(db, seed.coach, f"n{number}@example.com")


def test_the_second_step_needs_the_first_one_still_there(
    app: FastAPI, ready: TestClient, db: Session, seed: Seed, late: Session
) -> None:
    """The sessions of the account end while the code is being checked."""
    user = _late_user(late, seed)
    service = TwoFactorService(late, app.state.settings)
    pending = UserSession(id="gone", user_id=user.id, club_id=seed.club.id)
    with pytest.raises(NotAuthenticated):
        service.finish_forced_setup(pending, user, "127.0.0.1")
    assert not db.scalars(select(UserSession).where(UserSession.user_id == user.id)).all()


def test_a_refused_request_gets_its_page(
    app: FastAPI, ready: TestClient, db: Session, seed: Seed
) -> None:
    """The error page is made after the account was let go."""
    add_user(db, seed.club, "second", ADMIN_PASSWORD, Role.ADMIN)
    with TestClient(app) as second:
        web_login(second, "second", ADMIN_PASSWORD)
        assert _web(second, seed.coach.id, "role").status_code == 403
        assert _api(second, seed.coach.id, "role").status_code == 403
        for path in ("", "/password", "/reset-link", "/delete", "/restore"):
            r = second.post(f"/admin/users/nobody{path}", data={"password": NEW_PASSWORD})
            assert r.status_code == 404, path
        assert second.get("/").status_code == 200
