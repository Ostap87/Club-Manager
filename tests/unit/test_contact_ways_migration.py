"""profiles_0002 and athletes_0010: the preferred channel becomes the first way and comes back
on the way down; nobody is shown to families by the update."""

from __future__ import annotations

import json
import sqlite3
from pathlib import Path

from alembic import command
from alembic.autogenerate import compare_metadata
from alembic.migration import MigrationContext
from sqlalchemy import create_engine, inspect

from app.core import migrate
from app.core.db import Base
from tests.conftest import make_settings

NOW = "2026-01-01 00:00:00"
CHANNELS = {"U1": "telegram", "U2": "in_app", "U3": None, "U4": "email"}


def _channels(db: Path) -> dict[str, str | None]:
    with sqlite3.connect(db) as c:
        return dict(c.execute("SELECT user_id, preferred_channel FROM user_profile").fetchall())


def test_the_preferred_channel_is_kept_both_ways(tmp_path: Path) -> None:
    settings = make_settings(tmp_path)
    settings.ensure_dirs()
    cfg = migrate.alembic_config(settings)
    cfg.attributes["no_logging"] = True
    db = Path(str(cfg.get_main_option("sqlalchemy.url")).removeprefix("sqlite:///"))
    engine = create_engine(settings.db_url)

    command.upgrade(cfg, "heads")
    command.downgrade(cfg, "profiles_0001")
    with sqlite3.connect(db) as c:
        c.execute(
            "INSERT INTO club (id, name, slug, settings, created_at, updated_at)"
            " VALUES ('C1', 'C1', 'c1', '{}', ?, ?)",
            (NOW, NOW),
        )
        for uid, channel in CHANNELS.items():
            c.execute(
                "INSERT INTO user (id, username, display_name, password_hash, is_active,"
                " is_superadmin, must_change_password, totp_enabled, created_at, updated_at)"
                " VALUES (?, ?, ?, 'x', 1, 0, 0, 0, ?, ?)",
                (uid, uid.lower(), uid, NOW, NOW),
            )
            c.execute(
                "INSERT INTO user_profile (id, user_id, club_id, phone, preferred_channel,"
                " created_at, updated_at) VALUES (?, ?, 'C1', '+380671112233', ?, ?, ?)",
                (f"P{uid}", uid, channel, NOW, NOW),
            )

    command.upgrade(cfg, "heads")
    with sqlite3.connect(db) as c:
        rows = c.execute(
            "SELECT user_id, contact_ways, shown_to_families_at, phone FROM user_profile"
        ).fetchall()
    ways = {uid: json.loads(raw) if raw else None for uid, raw, _shown, _phone in rows}
    assert ways == {uid: [ch] if ch else None for uid, ch in CHANNELS.items()}
    assert all(shown is None and phone == "+380671112233" for _u, _w, shown, phone in rows)
    with engine.connect() as conn:
        assert compare_metadata(MigrationContext.configure(conn), Base.metadata) == []

    # Down: the first way the old version knew.
    with sqlite3.connect(db) as c:
        c.execute(
            "UPDATE user_profile SET contact_ways = ? WHERE user_id = 'U1'",
            (json.dumps(["viber", "phone", "telegram"]),),
        )
        c.execute(
            "UPDATE user_profile SET contact_ways = ? WHERE user_id = 'U4'",
            (json.dumps(["whatsapp"]),),
        )
    command.downgrade(cfg, "profiles_0001")
    assert _channels(db) == {"U1": "phone", "U2": "in_app", "U3": None, "U4": None}

    command.downgrade(cfg, "athletes_0009")
    for table in ("athlete", "athlete_parent"):
        assert "contact_ways" not in {c["name"] for c in inspect(engine).get_columns(table)}
    command.upgrade(cfg, "heads")
    assert "preferred_channel" not in {
        c["name"] for c in inspect(engine).get_columns("user_profile")
    }
    engine.dispose()
