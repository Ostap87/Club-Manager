"""Shared fixtures: an isolated data dir per test (migrated once, then copied), an app,
seeded club/admin/coach users and logged-in HTTP clients."""

from __future__ import annotations

import os
import re
import shutil
from collections.abc import Iterator
from dataclasses import dataclass
from datetime import UTC, date, datetime
from pathlib import Path

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

from app.core import clock, migrate, timezones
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


# ---- the clock of the tests ---------------------------------------------------------------
#
# The club's clock (``app.core.clock``) stands still for the whole run, at the moment the
# run began, so a run that crosses midnight still has one "today" from the first test to
# the last. ``SCM_TEST_NOW`` sets that moment on purpose (an ISO moment, UTC when it has
# no offset: ``SCM_TEST_NOW=2026-12-16T23:58:00``), to run the suite at another time of
# day, or on a day that is not the machine's.
#
# A test takes "today" from ``club_day()``, never from ``date.today()`` (the machine's
# day; ``tests/unit/test_clock_rule.py`` refuses it), and one that needs a certain moment
# replaces ``clock._utcnow`` itself for its own duration.
#
# Stored moments (``app.core.db.utcnow()``: ``created_at``, expiry of tokens) are not
# held: they are the real clock. So the day of a stored moment is not ``club_day()``; a
# test that looks at one works it out from the moment itself, or sets the moment.

TEST_NOW_ENV = "SCM_TEST_NOW"


def _session_moment() -> datetime:
    raw = os.environ.get(TEST_NOW_ENV, "").strip()
    if not raw:
        return datetime.now(UTC)
    try:
        moment = datetime.fromisoformat(raw)
    except ValueError:
        raise pytest.UsageError(
            f"{TEST_NOW_ENV}={raw!r} is not an ISO moment (2026-12-16T23:58:00)"
        ) from None
    return (moment if moment.tzinfo else moment.replace(tzinfo=UTC)).astimezone(UTC)


SESSION_MOMENT = _session_moment()


def club_now() -> datetime:
    """The wall clock of the test club for the whole run. The club of the tests did not
    choose a zone, so it is the installation's."""
    return SESSION_MOMENT.astimezone(timezones.installation_zone())


def club_day() -> date:
    """Which day it is in the test club for the whole run: what a test builds its dates
    from. The same at collection time (``TODAY = club_day()`` at the top of a file) and
    in the last test, also when midnight has passed in between."""
    return club_now().date()


def pytest_terminal_summary(terminalreporter: pytest.TerminalReporter, exitstatus: int) -> None:
    """Say which moment the run was held at when it matters: the run failed, or the
    moment was set on purpose."""
    chosen = bool(os.environ.get(TEST_NOW_ENV, "").strip())
    if exitstatus or chosen:
        how = (
            f"set by {TEST_NOW_ENV}" if chosen else f"the start of the run; {TEST_NOW_ENV} sets it"
        )
        terminalreporter.write_line(
            f"club clock of the tests: held at {SESSION_MOMENT.isoformat(timespec='seconds')}, "
            f"{club_day().isoformat()} in the club ({how})"
        )


def _held_moment() -> datetime:
    """What the club's clock reads in a test that did not set it: the moment of the run.

    T2.2 / follow-up: ``tests/api/test_membership_sessions.py`` (not ours to change while
    the membership module is rewritten) sets the application's day in its own way, from
    the time when every module asked ``date.today()``: it replaces the name ``date`` in
    the application's modules with a stand-in. The club's clock does not read that name,
    so it is told here: while the stand-in is in place, the clock is on the stand-in's
    day. Delete this branch when that file sets the moment through ``clock._utcnow``."""
    stand_in: type[date] = vars(clock).get("date", date)
    if stand_in is date:
        return SESSION_MOMENT
    here = club_now()
    return datetime.combine(stand_in.today(), here.time(), here.tzinfo).astimezone(UTC)


@pytest.fixture(autouse=True)
def session_clock(monkeypatch: pytest.MonkeyPatch) -> None:
    """Every test begins with the club's clock at the moment of the run."""
    monkeypatch.setattr(clock, "_utcnow", _held_moment)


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
    return data_dir / "scm.db"


@pytest.fixture
def settings(tmp_path: Path, template_db: Path) -> Settings:
    data_dir = tmp_path / "data"
    data_dir.mkdir()
    shutil.copy(template_db, data_dir / "scm.db")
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
