"""First-run setup wizard: register the first club and its manager."""

from __future__ import annotations

import re
from datetime import timedelta

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.config import Settings
from app.core.db import utcnow
from app.core.models import AuditLog, Club, Role, User, UserClub
from app.core.setup import service as setup_service
from tests.conftest import Seed, page_csrf

PASSWORD = "Club-setup-pass-2026"


def _form(client: TestClient, settings: Settings, **overrides: str) -> dict[str, str]:
    token = page_csrf(client, "/setup")
    data = {
        "csrf_token": token,
        "code": (settings.data_dir / "setup-code").read_text(encoding="utf-8").strip(),
        "club_name": "Тестовий клуб",
        "display_name": "Олена Менеджер",
        "username": "manager",
        "email": "Manager@Club.example",
        "password": PASSWORD,
        "password2": PASSWORD,
    }
    data.update(overrides)
    return data


def test_fresh_install_redirects_to_setup_and_writes_code(
    client: TestClient, settings: Settings
) -> None:
    r = client.get("/login", follow_redirects=False)
    assert r.status_code == 303 and r.headers["location"] == "/setup"
    assert client.get("/healthz").status_code == 200
    assert client.get("/api/v1/auth/me").status_code == 401
    assert client.get("/setup").status_code == 200
    assert (settings.data_dir / "setup-code").read_text(encoding="utf-8").strip()


def test_setup_creates_club_and_manager(
    client: TestClient, settings: Settings, db: Session
) -> None:
    r = client.post("/setup", data=_form(client, settings), follow_redirects=False)
    # The wizard goes on after the first sign-in: where the data is stored.
    assert r.status_code == 303 and r.headers["location"] == "/login?next=/setup/storage"
    assert not (settings.data_dir / "setup-code").exists()

    club = db.scalar(select(Club))
    user = db.scalar(select(User))
    assert club is not None and club.name == "Тестовий клуб" and club.slug
    assert user is not None and user.username == "manager" and user.is_superadmin
    assert user.email == "manager@club.example"
    membership = db.scalar(select(UserClub))
    assert membership is not None
    assert (membership.club_id, membership.role) == (club.id, Role.ADMIN.value)
    assert db.scalar(select(AuditLog).where(AuditLog.action == "setup")) is not None

    assert client.get("/setup").status_code == 404
    token = page_csrf(client, "/login?next=/setup/storage")
    r = client.post(
        "/login",
        data={
            "username": "manager",
            "password": PASSWORD,
            "csrf_token": token,
            "next": "/setup/storage",
        },
        follow_redirects=False,
    )
    assert r.status_code == 303 and r.headers["location"] == "/setup/storage"
    step = client.get("/setup/storage")
    assert step.status_code == 200 and "data-storage-skip" in step.text
    assert client.get("/").status_code == 200


def test_wrong_code_and_bad_input_are_rejected(
    client: TestClient, settings: Settings, db: Session
) -> None:
    for overrides, field in [
        ({"code": "0000-0000-0000"}, "Невірний код налаштування"),
        ({"club_name": "  "}, "Вкажіть назву клубу"),
        ({"password2": "something-else-123"}, "Паролі не збігаються"),
        ({"password": "short", "password2": "short"}, 'aria-invalid="true"'),
        ({"username": "x"}, 'aria-invalid="true"'),
        ({"email": ""}, "Вкажіть електронну пошту"),
        ({"email": "a@b.c, d@e.f"}, "Вкажіть одну адресу"),
    ]:
        r = client.post("/setup", data=_form(client, settings, **overrides))
        assert r.status_code == 400
        assert field in r.text
    assert db.scalar(select(User)) is None
    assert (settings.data_dir / "setup-code").exists()


def test_setup_is_gone_once_users_exist(client: TestClient, seed: Seed) -> None:
    assert client.get("/setup").status_code == 404
    token = page_csrf(client)
    r = client.post("/setup", data={"csrf_token": token, "code": "x"})
    assert r.status_code == 404
    assert client.get("/login", follow_redirects=False).status_code == 200


def test_first_steps_widget_and_dismiss(admin_client: TestClient, coach_client: TestClient) -> None:
    html = admin_client.get("/").text
    assert "Перші кроки" in html and "Додайте спортсменів" in html
    # No athletes yet: the list is open, above the daily actions.
    steps = html[html.index("data-home-first-steps") :]
    assert re.search(r'<details class="fold card p-0" open>', steps[: steps.index("<summary")])
    body = {"last_name": "Перший", "first_name": "Тест", "birth_date": "1990-01-01"}
    assert admin_client.post("/api/v1/athletes", json=body).status_code == 201
    html = admin_client.get("/").text
    # Later it is one closed line under them, with the progress and the next step.
    assert html.index("data-home-actions") < html.index("data-home-first-steps")
    steps = html[html.index("data-home-first-steps") :]
    line = steps[: steps.index("</summary>")]
    assert " open>" not in line and "Виконано" in line and "Далі: " in line
    assert "Перші кроки" not in coach_client.get("/").text
    assert coach_client.post("/dashboard/first-steps/dismiss").status_code == 403

    r = admin_client.post("/dashboard/first-steps/dismiss", follow_redirects=False)
    assert r.status_code == 303
    assert "Перші кроки" not in admin_client.get("/").text


def _code(settings: Settings) -> str:
    return (settings.data_dir / "setup-code").read_text(encoding="utf-8").strip()


def test_five_wrong_codes_lock_the_form_and_replace_the_code(
    client: TestClient, settings: Settings, db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    client.get("/setup")
    first = _code(settings)
    for _ in range(4):
        r = client.post("/setup", data=_form(client, settings, code="0000-0000-0000"))
        assert r.status_code == 400 and "Невірний код налаштування" in r.text
    assert _code(settings) == first
    r = client.post("/setup", data=_form(client, settings, code="0000-0000-0000"))
    assert r.status_code == 400 and "Забагато невдалих спроб" in r.text
    second = _code(settings)
    assert second and second != first
    # While the lock lasts even the right code is refused, and nothing is created.
    r = client.post("/setup", data=_form(client, settings))
    assert r.status_code == 400 and "Забагато невдалих спроб" in r.text
    assert db.scalar(select(User)) is None
    assert _code(settings) == second
    # Fifteen minutes later the new code works.
    later = utcnow() + setup_service.CODE_LOCK + timedelta(seconds=1)
    monkeypatch.setattr(setup_service, "utcnow", lambda: later)
    r = client.post("/setup", data=_form(client, settings), follow_redirects=False)
    assert r.status_code == 303
    assert db.scalar(select(User)) is not None
    assert not (settings.data_dir / "setup-attempts").exists()


def test_a_right_code_resets_the_count(client: TestClient, settings: Settings) -> None:
    client.get("/setup")
    for _ in range(4):
        client.post("/setup", data=_form(client, settings, code="0000-0000-0000"))
    # The right code with a wrong field: the code counts as right, the count starts again.
    r = client.post("/setup", data=_form(client, settings, club_name=" "))
    assert r.status_code == 400 and "Вкажіть назву клубу" in r.text
    for _ in range(4):
        r = client.post("/setup", data=_form(client, settings, code="0000-0000-0000"))
        assert "Невірний код налаштування" in r.text
    assert setup_service.locked_until(settings) is None
