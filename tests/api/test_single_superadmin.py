"""Exactly one super-administrator, the installation's owner (owner's decision,
19.12.2026): the database holds at most one, the setup wizard and the CLI never make a
second one, and a coach's ordinary administrator's powers are given and taken back."""

from __future__ import annotations

import importlib.util
import io
import sqlite3
from argparse import Namespace
from pathlib import Path
from types import ModuleType

import pytest
from alembic import command
from alembic.migration import MigrationContext
from alembic.operations import Operations
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import func, select
from sqlalchemy.dialects import postgresql
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session
from sqlalchemy.schema import CreateIndex

from app.cli import cmd_create_admin
from app.core import migrate
from app.core.config import Settings
from app.core.models import Club, Role, User, UserClub
from app.core.setup import service as setup_service
from tests.api.test_roles import _insert
from tests.conftest import (
    ADMIN_PASSWORD,
    COACH_PASSWORD,
    Seed,
    add_user,
    grant_powers,
    make_settings,
    page_csrf,
    web_login,
)

ROOT = Path(__file__).resolve().parents[2]
RIGHTS = "/api/v1/admin/admin-rights"
INDEX = "uq_user_single_superadmin"


def _superadmins(db: Session) -> int:
    db.expire_all()
    return int(db.scalar(select(func.count()).where(User.is_superadmin.is_(True))) or 0)


# ---- the database -------------------------------------------------------------------------


def test_the_database_refuses_a_second_superadmin(db: Session, seed: Seed) -> None:
    assert _superadmins(db) == 1
    with pytest.raises(IntegrityError):
        add_user(db, seed.club, "second", ADMIN_PASSWORD, Role.ADMIN, superadmin=True)
    db.rollback()
    # Flagging an existing account is refused the same way.
    coach = db.get(User, seed.coach.id)
    assert coach is not None
    coach.is_superadmin = True
    with pytest.raises(IntegrityError):
        db.commit()
    db.rollback()
    assert _superadmins(db) == 1
    # Ordinary accounts and ordinary administrators are not limited.
    add_user(db, seed.club, "deputy", ADMIN_PASSWORD, Role.ADMIN)
    add_user(db, seed.club, "deputy2", ADMIN_PASSWORD, Role.ADMIN)
    assert _superadmins(db) == 1


# ---- the migration ------------------------------------------------------------------------


def _migration() -> ModuleType:
    path = ROOT / "migrations" / "versions" / "core_0015_single_superadmin.py"
    spec = importlib.util.spec_from_file_location("core_0015_under_test", path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _indexes(path: Path) -> set[str]:
    with sqlite3.connect(path) as c:
        return {r[1] for r in c.execute('PRAGMA index_list("user")')}


@pytest.mark.parametrize("flagged", [0, 1])
def test_migration_adds_the_index_with_one_or_no_superadmin(tmp_path: Path, flagged: int) -> None:
    settings = make_settings(tmp_path)
    settings.ensure_dirs()
    cfg = migrate.alembic_config(settings)
    cfg.attributes["no_logging"] = True
    path = Path(str(cfg.get_main_option("sqlalchemy.url")).removeprefix("sqlite:///"))
    command.upgrade(cfg, "heads")
    assert INDEX in _indexes(path)
    command.downgrade(cfg, "core@core_0014")
    assert INDEX not in _indexes(path)
    with sqlite3.connect(path) as c:
        for i, uid in enumerate(("U_ROOT", "U_ADMIN", "U_COACH")):
            _insert(c, "user", id=uid, username=uid.lower(), is_superadmin=int(i < flagged))
    command.upgrade(cfg, "heads")
    assert INDEX in _indexes(path)
    with sqlite3.connect(path) as c, pytest.raises(sqlite3.IntegrityError):
        c.execute('UPDATE "user" SET is_superadmin = 1')


def test_migration_stops_on_two_superadmins_and_names_only_the_count(tmp_path: Path) -> None:
    settings = make_settings(tmp_path)
    settings.ensure_dirs()
    cfg = migrate.alembic_config(settings)
    cfg.attributes["no_logging"] = True
    path = Path(str(cfg.get_main_option("sqlalchemy.url")).removeprefix("sqlite:///"))
    command.upgrade(cfg, "heads")
    command.downgrade(cfg, "core@core_0014")
    with sqlite3.connect(path) as c:
        for uid in ("U_FIRST", "U_SECOND"):
            _insert(c, "user", id=uid, username=f"name_{uid.lower()}", is_superadmin=1)
    with pytest.raises(RuntimeError) as err:
        command.upgrade(cfg, "heads")
    message = str(err.value)
    assert "2 users are marked as the super-administrator" in message
    assert "set is_superadmin to false for every other one" in message
    assert "name_u_" not in message and "U_FIRST" not in message
    # Nothing was changed: both are still flagged, no index.
    assert INDEX not in _indexes(path)
    with sqlite3.connect(path) as c:
        assert c.execute('SELECT count(*) FROM "user" WHERE is_superadmin').fetchone()[0] == 2
        # The owner resolves it by hand; then the migration passes.
        c.execute("UPDATE \"user\" SET is_superadmin = 0 WHERE id = 'U_SECOND'")
    command.upgrade(cfg, "heads")
    assert INDEX in _indexes(path)


def test_migration_and_model_compile_for_postgresql() -> None:
    m = _migration()
    pg = postgresql.dialect()
    count_sql = str(m.count_flagged().compile(dialect=pg))
    assert "count(*)" in count_sql and "is_superadmin IS true" in count_sql
    buf = io.StringIO()
    ctx = MigrationContext.configure(
        dialect_name="postgresql", opts={"as_sql": True, "output_buffer": buf}
    )
    with Operations.context(ctx):
        m.create_index()
        m.downgrade()
    ddl = " ".join(buf.getvalue().split())
    assert f'CREATE UNIQUE INDEX {INDEX} ON "user" (is_superadmin) WHERE is_superadmin' in ddl
    assert f"DROP INDEX {INDEX}" in ddl
    # The model declares the same index.
    (index,) = (i for i in User.__table__.indexes if i.name == INDEX)
    model_ddl = " ".join(str(CreateIndex(index).compile(dialect=pg)).split())
    assert model_ddl == f'CREATE UNIQUE INDEX {INDEX} ON "user" (is_superadmin) WHERE is_superadmin'


# ---- the setup wizard and the CLI ---------------------------------------------------------


def test_setup_never_creates_a_second_superadmin(
    client: TestClient,
    settings: Settings,
    db: Session,
    seed: Seed,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    form = setup_service.SetupForm(
        club_name="Second Club",
        display_name="Intruder",
        username="intruder",
        email="intruder@example.com",
        password="Setup-Pass-2026-long",
        password2="Setup-Pass-2026-long",
    )
    with pytest.raises(setup_service.SetupDone):
        setup_service.create_club_and_manager(db, form)
    db.rollback()
    # A request that passed the first-run check before the owner finished (a race, a
    # stale page) is refused when it writes.
    monkeypatch.setattr(setup_service, "needs_setup", lambda _db: True)
    token = page_csrf(client, "/setup")
    code = (settings.data_dir / "setup-code").read_text(encoding="utf-8").strip()
    r = client.post(
        "/setup",
        data={
            "csrf_token": token,
            "code": code,
            "club_name": form.club_name,
            "display_name": form.display_name,
            "username": form.username,
            "email": form.email,
            "password": form.password,
            "password2": form.password2,
        },
        follow_redirects=False,
    )
    assert r.status_code == 404
    assert _superadmins(db) == 1
    assert db.scalar(select(User).where(User.username == "intruder")) is None
    assert db.scalar(select(Club).where(Club.name == "Second Club")) is None


def test_cli_after_the_owner_creates_an_ordinary_administrator(
    settings: Settings,
    db: Session,
    seed: Seed,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.setattr("sys.stdin", io.StringIO("Second-Secret-Pass-2\n"))
    args = Namespace(
        username="deputy",
        display_name="Deputy",
        club=None,
        club_name=None,
        password_stdin=True,
        email="deputy@example.com",
    )
    cmd_create_admin(settings, args)
    assert "Created admin 'deputy'" in capsys.readouterr().out
    deputy = db.scalar(select(User).where(User.username == "deputy"))
    assert deputy is not None and not deputy.is_superadmin
    assert _superadmins(db) == 1


# ---- a coach's administrator's powers: given and taken back -------------------------------


def _signed_in(app: FastAPI, username: str, password: str) -> TestClient:
    c = TestClient(app)
    web_login(c, username, password)
    return c


def test_a_coachs_admin_powers_are_given_and_taken_back_at_once(
    app: FastAPI, admin_client: TestClient, db: Session, seed: Seed
) -> None:
    coach_id = seed.coach.id

    def powers(enabled: bool) -> None:
        if enabled:
            r = grant_powers(admin_client, db, coach_id)
        else:
            r = admin_client.put(f"{RIGHTS}/people/{coach_id}", json={"enabled": False})
        assert r.status_code == 204, r.text

    for _round in range(2):  # given, taken, given again, taken again
        powers(True)
        powered = _signed_in(app, "coach", COACH_PASSWORD)
        assert powered.get("/api/v1/admin/users").status_code == 200
        membership = db.get(UserClub, (coach_id, seed.club.id))
        db.refresh(membership)
        assert membership is not None and membership.admin_rights
        # An ordinary administrator, never the super-administrator.
        assert _superadmins(db) == 1
        assert powered.get("/api/v1/auth/me").json()["role"] == "admin"

        powers(False)
        # The very next request of the powered session is refused...
        assert powered.get("/api/v1/admin/users").status_code == 401
        # ...and a new sign-in is a plain coach.
        plain = _signed_in(app, "coach", COACH_PASSWORD)
        assert plain.get("/api/v1/admin/users").status_code == 403
        db.refresh(membership)
        assert not membership.admin_rights


def test_only_the_superadmin_gives_or_takes_the_powers(
    app: FastAPI, admin_client: TestClient, db: Session, seed: Seed
) -> None:
    add_user(db, seed.club, "deputy", ADMIN_PASSWORD, Role.ADMIN)
    deputy = _signed_in(app, "deputy", ADMIN_PASSWORD)
    coach_id = seed.coach.id
    r = deputy.put(f"{RIGHTS}/people/{coach_id}", json={"enabled": True})
    assert r.status_code in (403, 404)
    assert (
        admin_client.put(f"{RIGHTS}/people/{coach_id}", json={"enabled": True}).status_code == 204
    )
    r = deputy.put(f"{RIGHTS}/people/{coach_id}", json={"enabled": False})
    assert r.status_code in (403, 404)
    membership = db.get(UserClub, (coach_id, seed.club.id))
    db.refresh(membership)
    assert membership is not None and membership.admin_rights
