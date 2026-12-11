"""Shared fixtures: an isolated data dir per test (migrated once, then copied), an app,
seeded club/admin/coach users and logged-in HTTP clients."""

from __future__ import annotations

import re
import shutil
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

from app.core import migrate
from app.core.audit.service import bind_actor
from app.core.auth.passwords import hash_password
from app.core.config import DEFAULT_MODULES, Settings
from app.core.context import Actor
from app.core.db import get_db
from app.core.models import Club, Role, User, UserClub

TEST_MODULES = [*DEFAULT_MODULES, "tests.support.sample_module"]
ADMIN_PASSWORD = "Admin-Pass-2026!"
COACH_PASSWORD = "Coach-Pass-2026!"
CSRF_RE = re.compile(r'name="csrf_token" value="([^"]+)"')


def make_settings(data_dir: Path, **overrides: object) -> Settings:
    values: dict[str, object] = {
        "env": "test",
        "data_dir": data_dir,
        "secret_key": "test-secret-key-not-for-production-use-0123456789",
        "modules": TEST_MODULES,
        "backup_enabled": False,
        "_env_file": None,
    }
    values.update(overrides)
    return Settings(**values)  # type: ignore[arg-type]


@pytest.fixture(scope="session")
def template_db(tmp_path_factory: pytest.TempPathFactory) -> Path:
    data_dir = tmp_path_factory.mktemp("template")
    settings = make_settings(data_dir)
    cfg = migrate.alembic_config(settings)
    cfg.attributes["no_logging"] = True
    from alembic import command

    settings.ensure_dirs()
    command.upgrade(cfg, "heads")
    return data_dir / "garda.db"


@pytest.fixture
def settings(tmp_path: Path, template_db: Path) -> Settings:
    data_dir = tmp_path / "data"
    data_dir.mkdir()
    shutil.copy(template_db, data_dir / "garda.db")
    return make_settings(data_dir)


@pytest.fixture
def app(settings: Settings) -> Iterator[FastAPI]:
    from app.main import create_app

    application = create_app(settings)
    yield application
    get_db().engine.dispose()


@pytest.fixture
def db(app: FastAPI) -> Iterator[Session]:
    session = get_db().session()
    bind_actor(session, Actor(None, "test", None, None))
    yield session
    session.close()


@dataclass
class Seed:
    club: Club
    admin: User
    coach: User


def add_user(
    db: Session,
    club: Club,
    username: str,
    password: str,
    role: Role,
    *,
    superadmin: bool = False,
    must_change: bool = False,
) -> User:
    user = User(
        username=username,
        display_name=username.title(),
        password_hash=hash_password(password),
        is_superadmin=superadmin,
        must_change_password=must_change,
    )
    db.add(user)
    db.flush()
    db.add(UserClub(user_id=user.id, club_id=club.id, role=role.value))
    db.commit()
    return user


@pytest.fixture
def seed(db: Session) -> Seed:
    club = Club(name="Test Club", slug="test-club")
    db.add(club)
    db.flush()
    admin = add_user(db, club, "admin", ADMIN_PASSWORD, Role.ADMIN, superadmin=True)
    coach = add_user(db, club, "coach", COACH_PASSWORD, Role.COACH)
    return Seed(club, admin, coach)


def page_csrf(client: TestClient, path: str = "/login") -> str:
    match = CSRF_RE.search(client.get(path).text)
    assert match, f"no csrf token on {path}"
    return match.group(1)


def web_login(client: TestClient, username: str, password: str) -> None:
    token = page_csrf(client)
    r = client.post(
        "/login",
        data={"username": username, "password": password, "csrf_token": token, "next": "/"},
        follow_redirects=False,
    )
    assert r.status_code == 303, r.text
    me = client.get("/api/v1/auth/me")
    assert me.status_code == 200
    client.headers["X-CSRF-Token"] = me.json()["csrf_token"]


@pytest.fixture
def client(app: FastAPI) -> Iterator[TestClient]:
    with TestClient(app) as c:
        yield c


@pytest.fixture
def admin_client(app: FastAPI, seed: Seed) -> Iterator[TestClient]:
    with TestClient(app) as c:
        web_login(c, "admin", ADMIN_PASSWORD)
        yield c


@pytest.fixture
def coach_client(app: FastAPI, seed: Seed) -> Iterator[TestClient]:
    with TestClient(app) as c:
        web_login(c, "coach", COACH_PASSWORD)
        yield c
