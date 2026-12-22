"""Migrations, CLI and static asset helpers."""

from __future__ import annotations

import io
from argparse import Namespace

import pytest
from alembic.autogenerate import compare_metadata
from alembic.migration import MigrationContext
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, select

from app.cli import cmd_create_admin
from app.core.config import Settings
from app.core.db import Base
from app.core.models import Club, User
from app.core.version import APP_VERSION
from app.core.web.templating import static_url


def test_sidebar_matches_api_version(admin_client: TestClient) -> None:
    assert f"Версія {APP_VERSION}" in admin_client.get("/").text
    assert admin_client.app.version == APP_VERSION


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
    assert "super-admin" in out and "Warning" not in out
    # Scripted without an address: refused unless --no-email says so.
    monkeypatch.setattr("sys.stdin", io.StringIO("Second-Secret-Pass-2\n"))
    with pytest.raises(SystemExit, match="--email is required"):
        cmd_create_admin(settings, _admin_args(username="deputy", display_name="Deputy"))
    monkeypatch.setattr("sys.stdin", io.StringIO("Second-Secret-Pass-2\n"))
    cmd_create_admin(settings, _admin_args(username="deputy", display_name="Deputy", no_email=True))
    assert "Warning: --no-email" in capsys.readouterr().out
    with pytest.raises(SystemExit):
        cmd_create_admin(settings, _admin_args(username="third", email="a@b.c, d@e.f"))
    with pytest.raises(SystemExit, match="not both"):
        cmd_create_admin(settings, _admin_args(username="fourth", email="x@y.z", no_email=True))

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
        cmd_create_admin(settings, _admin_args(email="boss@club.example"))


def test_static_url_is_versioned() -> None:
    assert static_url("img/favicon.svg").startswith("/static/img/favicon.svg?v=")
    assert static_url("missing/file.js") == "/static/missing/file.js"


def test_release_invalidates_unchanged_assets(monkeypatch: pytest.MonkeyPatch) -> None:
    from app.core.web import templating

    assets = ("js/app.js", "css/app.css")
    before = [static_url(path) for path in assets]
    monkeypatch.setattr(templating, "APP_VERSION", "next")
    for path, previous in zip(assets, before, strict=True):
        assert static_url(path) != previous
