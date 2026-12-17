"""Migrations, CLI and static asset helpers."""

from __future__ import annotations

import io
from argparse import Namespace

import pytest
from alembic.autogenerate import compare_metadata
from alembic.migration import MigrationContext
from sqlalchemy import create_engine, select

from app.cli import cmd_create_admin
from app.core.config import Settings
from app.core.db import Base
from app.core.models import Club, User
from app.core.web.templating import static_url


def test_migrations_match_models(settings: Settings) -> None:
    engine = create_engine(settings.db_url)
    with engine.connect() as conn:
        diff = compare_metadata(MigrationContext.configure(conn), Base.metadata)
    engine.dispose()
    assert diff == []


def _admin_args(**kw: object) -> Namespace:
    base: dict[str, object] = {
        "username": "boss",
        "display_name": "Boss",
        "club": None,
        "club_name": "Fresh Club",
        "password_stdin": True,
    }
    base.update(kw)
    return Namespace(**base)


def test_create_admin_cli(
    settings: Settings, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setattr("sys.stdin", io.StringIO("Very-Secret-Pass-1\n"))
    cmd_create_admin(settings, _admin_args(email="Boss@Club.example"))
    out = capsys.readouterr().out
    assert "super-admin" in out and "Warning: no --email" not in out
    monkeypatch.setattr("sys.stdin", io.StringIO("Second-Secret-Pass-2\n"))
    cmd_create_admin(settings, _admin_args(username="deputy", display_name="Deputy"))
    assert "Warning: no --email" in capsys.readouterr().out
    with pytest.raises(SystemExit):
        cmd_create_admin(settings, _admin_args(username="third", email="a@b.c, d@e.f"))

    engine = create_engine(settings.db_url)
    with engine.connect() as conn:
        clubs = list(conn.scalars(select(Club.name)))
        supers = dict(conn.execute(select(User.username, User.is_superadmin)).all())
        emails = dict(conn.execute(select(User.username, User.email)).all())
    engine.dispose()
    assert clubs == ["Fresh Club"]
    assert supers == {"boss": True, "deputy": False}
    assert emails == {"boss": "boss@club.example", "deputy": None}


def test_create_admin_rejects_weak_password(
    settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr("sys.stdin", io.StringIO("short\n"))
    with pytest.raises(SystemExit):
        cmd_create_admin(settings, _admin_args())


def test_static_url_is_versioned() -> None:
    assert static_url("img/favicon.svg").startswith("/static/img/favicon.svg?v=")
    assert static_url("missing/file.js") == "/static/missing/file.js"
