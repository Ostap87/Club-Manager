"""The upgrade rehearsal must notice what it is there for: a lost row, a changed value, a
file that differs, a table left behind, a letter sent twice. The rehearsal itself (minutes,
a second source tree) is run by hand before a release: docs/release-checklist.md."""

from __future__ import annotations

import json
import os
import smtplib
import socket
import sqlite3
import subprocess
import sys
import threading
from contextlib import closing
from email.message import EmailMessage
from pathlib import Path

import pytest

from app.core import migrate
from tests.conftest import make_settings

SCRIPTS = Path(__file__).resolve().parents[2] / "scripts"
sys.path.insert(0, str(SCRIPTS))
try:
    import rehearsal_inside as inside
    import upgrade_rehearsal as rehearsal
finally:
    sys.path.remove(str(SCRIPTS))

SENT, QUEUED = inside.SENT_TITLE, inside.QUEUED_TITLE


def change(db: Path, *statements: str) -> None:
    with closing(sqlite3.connect(db)) as conn, conn:
        for statement in statements:
            conn.execute(statement)


@pytest.fixture
def db(tmp_path: Path) -> Path:
    path = tmp_path / "scm.db"
    change(
        path,
        "CREATE TABLE alembic_version (version_num TEXT)",
        "INSERT INTO alembic_version VALUES ('core_0001')",
        "CREATE TABLE club (id TEXT PRIMARY KEY, name TEXT)",
        "CREATE TABLE athlete (id TEXT PRIMARY KEY, club_id TEXT REFERENCES club (id), w)",
        "CREATE INDEX ix_athlete_club ON athlete (club_id)",
        "CREATE TABLE link (a TEXT, b TEXT, n INTEGER, PRIMARY KEY (a, b))",
        "INSERT INTO club VALUES ('C1', 'One')",
        "INSERT INTO athlete VALUES ('A1', 'C1', 1), ('A2', 'C1', 2)",
        "INSERT INTO link VALUES ('x', 'y', 1), ('x', 'z', 2)",
    )
    return path


# ---- rows and tables ----------------------------------------------------------------------


def test_new_tables_and_columns_are_no_difference_of_the_old_rows(db: Path) -> None:
    before = rehearsal.snapshot(db)
    change(db, "CREATE TABLE poll (id TEXT)", "ALTER TABLE club ADD COLUMN city TEXT")
    after = rehearsal.snapshot(db)

    assert before.total == 5
    assert rehearsal.compare_rows(before, after) == []
    assert rehearsal.compare_shape(before, after) == [
        "poll: table left behind",
        "club: column city left behind",
    ]


@pytest.mark.parametrize(
    ("statement", "problem"),
    [
        ("DELETE FROM athlete WHERE id = 'A2'", "athlete: 1 of 2 rows lost"),
        ("DELETE FROM link WHERE b = 'z'", "link: 1 of 2 rows lost"),
        ("UPDATE athlete SET w = 3", "athlete.w: 2 values changed or gone"),
        ("UPDATE athlete SET w = '1' WHERE id = 'A1'", "athlete.w: 1 values changed or gone"),
        ("UPDATE club SET name = NULL", "club.name: 1 values changed or gone"),
        ("ALTER TABLE club DROP COLUMN name", "club.name: 1 values changed or gone"),
        ("INSERT INTO club VALUES ('C2', 'Two')", "club: 1 new rows"),
        ("DROP TABLE link", "link: the table is gone"),
    ],
)
def test_every_kind_of_loss_is_named_without_a_value(
    db: Path, statement: str, problem: str
) -> None:
    before = rehearsal.snapshot(db)
    change(db, statement)

    assert rehearsal.compare_rows(before, rehearsal.snapshot(db)) == [problem]


def test_an_allowance_covers_only_what_it_names(db: Path) -> None:
    before = rehearsal.snapshot(db)
    change(db, "UPDATE athlete SET w = 3, club_id = NULL", "INSERT INTO club VALUES ('C2', '')")

    problems = rehearsal.compare_rows(
        before, rehearsal.snapshot(db), allow_changes=["athlete.w"], allow_new_rows=["club"]
    )

    assert problems == ["athlete.club_id: 2 values changed or gone"]


def test_a_dropped_index_and_reference_are_noticed(db: Path) -> None:
    before = rehearsal.snapshot(db)
    change(
        db,
        "ALTER TABLE athlete RENAME TO old_athlete",
        "DROP INDEX ix_athlete_club",
        "CREATE TABLE athlete (id TEXT PRIMARY KEY, club_id TEXT, w)",
        "DROP TABLE old_athlete",
    )

    problems = rehearsal.compare_shape(before, rehearsal.snapshot(db))

    assert len(problems) == 2
    assert "athlete: index ix_athlete_club missing" in problems
    assert any(p.startswith("athlete: reference") and p.endswith("missing") for p in problems)


def test_a_broken_reference_is_found_by_sqlite(db: Path) -> None:
    assert rehearsal.sqlite_problems(db) == []
    change(db, "UPDATE athlete SET club_id = 'gone'")
    assert rehearsal.sqlite_problems(db) == ["foreign_key_check: athlete -> club: 2"]


def test_a_missing_database_is_an_error_not_an_empty_one(tmp_path: Path) -> None:
    with pytest.raises(rehearsal.RehearsalError):
        rehearsal.snapshot(tmp_path / "scm.db")
    assert not (tmp_path / "scm.db").exists()


# ---- files and letters --------------------------------------------------------------------


def test_files_are_compared_by_content(tmp_path: Path) -> None:
    for name in ("same.jpg", "changed.pdf", "lost.pdf"):
        (tmp_path / name).write_bytes(name.encode())
    before = rehearsal.checksums(tmp_path)
    assert rehearsal.compare_files(before, rehearsal.checksums(tmp_path)) == []

    (tmp_path / "changed.pdf").write_bytes(b"other")
    (tmp_path / "lost.pdf").rename(tmp_path / "added.pdf")

    assert rehearsal.compare_files(before, rehearsal.checksums(tmp_path)) == [
        "uploads: 1 files lost",
        "uploads: 1 files added",
        "uploads: 1 files changed",
    ]


@pytest.mark.parametrize(
    ("rounds", "problems"),
    [
        ([[SENT], [QUEUED, "a new reminder"], [], []], 0),
        ([[SENT], [QUEUED, SENT], [], []], 1),  # sent again by the new version
        ([[SENT], [QUEUED], [QUEUED], []], 2),  # and again after a restart
        ([[SENT], [], [], []], 1),  # the queued one was lost
        ([[SENT], [QUEUED], [], ["a new reminder"]], 1),
        ([[], [QUEUED, SENT], [], []], 1),  # nothing was sent before the upgrade
    ],
)
def test_repeated_and_lost_letters(rounds: list[list[str]], problems: int) -> None:
    assert len(rehearsal.letter_problems(rounds)) == problems


def test_the_mail_server_checks_the_password_and_writes_the_letter_down(tmp_path: Path) -> None:
    log = tmp_path / "letters.jsonl"
    sink = inside.SmtpSink(0, log, "right")
    threading.Thread(target=sink.serve_forever, daemon=True).start()
    letter = EmailMessage()
    letter["Subject"], letter["To"] = "Лист", "a@example.org"
    letter.set_content(".one dot\n")
    try:
        with smtplib.SMTP("127.0.0.1", sink.port, timeout=10) as smtp:
            with pytest.raises(smtplib.SMTPAuthenticationError):
                smtp.login("club", "wrong")
            smtp.login("club", "right")
            smtp.send_message(letter, "club@example.org")
    finally:
        sink.shutdown()
        sink.server_close()

    assert [json.loads(x) for x in log.read_text("utf-8").splitlines()] == [
        {"to": ["a@example.org"], "subject": "Лист"}
    ]


# ---- safety -------------------------------------------------------------------------------


def test_a_folder_with_anything_in_it_is_never_the_work_folder(tmp_path: Path) -> None:
    (tmp_path / "scm.db").write_bytes(b"real data")
    with pytest.raises(rehearsal.RehearsalError):
        rehearsal.work_folder(tmp_path)
    assert rehearsal.work_folder(tmp_path / "new").is_dir()


def test_settings_of_the_computer_do_not_reach_the_rehearsal(tmp_path: Path) -> None:
    base = {
        "PATH": "p",
        "SCM_DATABASE_URL": "sqlite:///real.db",
        "scm_notify_telegram_bot_token": "t",
        "SCM_DATA_DIR": "real",
    }
    env = rehearsal.child_env(tmp_path, base, SCM_NOTIFY_DRY_RUN="false")

    assert env["PATH"] == "p"
    assert env["SCM_DATA_DIR"] == str(tmp_path)
    assert env["SCM_NOTIFY_DRY_RUN"] == "false"
    assert "SCM_DATABASE_URL" not in env
    assert "scm_notify_telegram_bot_token" not in env


def test_a_tree_with_its_own_settings_file_is_refused(tmp_path: Path) -> None:
    (tmp_path / "app").mkdir()
    (tmp_path / "app" / "cli.py").touch()
    rehearsal.Version(tmp_path, tmp_path)
    (tmp_path / ".env").touch()
    with pytest.raises(rehearsal.RehearsalError):
        rehearsal.Version(tmp_path, tmp_path)


def test_only_this_computer_can_be_reached(tmp_path: Path) -> None:
    """In a process of its own: the network stays closed for the rest of its life."""
    code = """
import socket, sys
sys.path.insert(0, sys.argv[1])
import rehearsal_inside as inside
inside.close_network()
for attempt in (
    lambda: socket.create_connection(("smtp.example.com", 465), 5),
    lambda: socket.create_connection(("192.0.2.1", 80), 5),
    lambda: socket.socket().connect_ex(("192.0.2.1", 80)),
):
    try:
        attempt()
    except OSError as e:
        assert "no network" in str(e), e
    else:
        raise SystemExit("connected")
listener = socket.create_server(("127.0.0.1", 0))
socket.create_connection(("localhost", listener.getsockname()[1]), 5).close()
"""
    log = tmp_path / "blocked.txt"
    env = rehearsal.child_env(tmp_path, {**os.environ, inside.BLOCKED_LOG: str(log)})
    subprocess.run([sys.executable, "-c", code, str(SCRIPTS)], check=True, env=env)  # noqa: S603
    assert log.read_text("utf-8").split() == ["smtp.example.com", "192.0.2.1", "192.0.2.1"]
    assert socket.socket.connect.__name__ == "connect"


# ---- going back ---------------------------------------------------------------------------


def test_downgrade_undoes_only_what_the_old_version_does_not_know(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A whole module and the last two core revisions are taken for new; everything else
    stays, and the result can be upgraded again."""
    settings = make_settings(tmp_path)
    monkeypatch.setattr(inside, "_load", lambda: settings)
    migrate.upgrade(settings)
    found = inside.revisions()
    assert found["pending"] == []
    new = {"core_0014", "core_0015", "cloud_0001", "cloud_0002"}
    before = rehearsal.snapshot(tmp_path / "scm.db")

    undone = inside.downgrade_to(set(found["all"]) - new)

    assert set(undone) == new
    assert undone.index("core_0015") < undone.index("core_0014")
    assert set(inside.revisions()["pending"]) == new
    assert "cloud_account" not in rehearsal.snapshot(tmp_path / "scm.db").rows
    migrate.upgrade(settings)
    assert rehearsal.compare_shape(before, rehearsal.snapshot(tmp_path / "scm.db")) == []
