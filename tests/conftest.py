"""Shared fixtures: an isolated data dir per test (migrated once, then copied), an app,
seeded club/admin/coach users and logged-in HTTP clients."""

from __future__ import annotations

import functools
import inspect
import os
import re
import shutil
from collections.abc import Iterator
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
from argon2 import PasswordHasher
from fastapi import FastAPI
from fastapi.dependencies import utils as fastapi_dependencies
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

from app.core import clock, migrate, timezones
from app.core.audit.service import bind_actor
from app.core.auth import passwords
from app.core.auth.passwords import hash_password
from app.core.config import DEFAULT_MODULES, Settings
from app.core.context import Actor
from app.core.db import get_db, utcnow
from app.core.models import Club, Role, User, UserClub
from app.modules.notifications.codes import tries
from app.modules.telegram_hub import updates
from tests.support import postgres, shard

TEST_MODULES = [*DEFAULT_MODULES, "tests.support.sample_module"]
ADMIN_PASSWORD = "Admin-Pass-2026!"
COACH_PASSWORD = "Coach-Pass-2026!"
CSRF_RE = re.compile(r'name="csrf_token" value="([^"]+)"')


# ---- passwords of the tests --------------------------------------------------------------
#
# Almost every test makes two accounts and signs in: with the real cost (0.1 s and 64 MiB a
# hash) that is a good part of the whole run. The tests hash with the least cost, the same
# algorithm. ``REAL_HASHER`` is what the program uses (tests/unit/test_passwords.py).

REAL_HASHER = passwords._hasher
passwords._hasher = PasswordHasher(time_cost=1, memory_cost=8, parallelism=1)
passwords._DUMMY_HASH = passwords._hasher.hash("timing-equaliser-not-a-password")


# ---- one reading of every route for the whole run -------------------------------------------
#
# Every test builds the application anew, and FastAPI then reads the signature of every route
# and dependency again: about half the time of a small test. A function's signature does not
# change during a run, so it is read once.

_read_signature = fastapi_dependencies.get_typed_signature
_read_once = functools.lru_cache(maxsize=None)(_read_signature)


def _typed_signature(call: Any) -> inspect.Signature:
    try:
        return _read_once(call)
    except TypeError:  # a callable that cannot be a key
        return _read_signature(call)


fastapi_dependencies.get_typed_signature = _typed_signature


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


# ---- SQLite, or PostgreSQL when it is asked for (tests/support/postgres.py) ------------------


def pytest_addoption(parser: pytest.Parser) -> None:
    parser.addoption(
        postgres.OPTION,
        default=os.environ.get(postgres.VARIABLE, "").strip(),
        help="a PostgreSQL server for the tests: postgresql+psycopg://user:password@host/db",
    )


def pytest_configure(config: pytest.Config) -> None:
    postgres.use(config.getoption(postgres.OPTION))


def pytest_unconfigure(config: pytest.Config) -> None:
    if postgres.server is not None:
        postgres.server.close()


def pytest_runtest_setup(item: pytest.Item) -> None:
    for mark in item.iter_markers("sqlite_only"):
        if not mark.args:
            raise pytest.UsageError(f"{item.nodeid}: sqlite_only needs a reason")
        if postgres.server is not None:
            pytest.skip(f"about SQLite only: {mark.args[0]}")


@pytest.hookimpl(trylast=True)
def pytest_collection_modifyitems(config: pytest.Config, items: list[pytest.Item]) -> None:
    """CI runs the suite in parts (``tests/support/shard.py``); without the variable
    nothing changes."""
    raw = os.environ.get(shard.SHARD_ENV, "").strip()
    if not raw:
        return
    try:
        part, parts = shard.parse(raw)
    except ValueError:
        raise pytest.UsageError(f"{shard.SHARD_ENV}={raw!r} is not a part such as 2/8") from None
    files = [item.nodeid.partition("::")[0] for item in items]
    where = shard.assign(files, parts)
    mine = [item for item, name in zip(items, files, strict=True) if where[name] == part]
    others = [item for item, name in zip(items, files, strict=True) if where[name] != part]
    config.hook.pytest_deselected(items=others)
    items[:] = mine


def grant_powers(admin: TestClient, db: Session, user_id: str) -> Any:
    """The super-administrator gives a coach the administrator's powers. The person then
    sets a new password; here the same one again, so that a test signs in as before."""
    user = db.get(User, user_id)
    assert user is not None
    db.refresh(user)
    kept = user.password_hash, user.must_change_password
    body = {"enabled": True, "confirmed_email": user.email}
    r = admin.put(f"/api/v1/admin/admin-rights/people/{user_id}", json=body)
    if r.status_code == 204:
        db.refresh(user)
        user.password_hash, user.must_change_password = kept
        db.commit()
    return r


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


@pytest.fixture(autouse=True)
def session_clock(monkeypatch: pytest.MonkeyPatch) -> None:
    """Every test begins with the club's clock at the moment of the run."""
    monkeypatch.setattr(clock, "_utcnow", lambda: SESSION_MOMENT)


@pytest.fixture(autouse=True)
def no_wrong_codes_yet() -> None:
    """The count of wrong Telegram codes lives in the process: every test has its own."""
    tries.reset()
    updates._told.clear()


@pytest.fixture(autouse=True)
def databases_of_the_test() -> Iterator[None]:
    """On PostgreSQL: the copies a test asked for go when everything else of it is over."""
    yield
    if postgres.server is not None:
        postgres.server.drop_copies()


def make_settings(data_dir: Path, **overrides: object) -> Settings:
    values: dict[str, object] = {
        "env": "test",
        "data_dir": data_dir,
        "secret_key": "test-secret-key-not-for-production-use-0123456789",
        "modules": TEST_MODULES,
        "backup_enabled": False,
        "_env_file": None,
    }
    if postgres.server is not None and postgres.server.wanted(data_dir):
        values["database_url"] = postgres.server.of(data_dir)
    values.update(overrides)
    return Settings(**values)  # type: ignore[arg-type]


@pytest.fixture(scope="session")
def template_db(tmp_path_factory: pytest.TempPathFactory) -> Path:
    data_dir = tmp_path_factory.mktemp("template")
    server = postgres.server
    overrides = {} if server is None else {"database_url": server.make_template()}
    settings = make_settings(data_dir, **overrides)
    cfg = migrate.alembic_config(settings)
    cfg.attributes["no_logging"] = True
    from alembic import command

    settings.ensure_dirs()
    command.upgrade(cfg, "heads")
    if server is not None:
        (data_dir / "scm.db").write_bytes(postgres.MARK)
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
    # inherit_defaults=False: a test coach has only the levels the test grants (the
    # rights before the roles), not the coach role's defaults.
    db.add(UserClub(user_id=user.id, club_id=club.id, role=role.value, inherit_defaults=False))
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


def clock_was_ahead(monkeypatch: pytest.MonkeyPatch, module: Any, days: int = 30) -> None:
    """The server's clock is put right after it was ``days`` days ahead: for ``module``
    everything stored so far is dated in the future."""
    monkeypatch.setattr(module, "utcnow", lambda: utcnow() - timedelta(days=days))
