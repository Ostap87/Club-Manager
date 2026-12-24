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
from types import SimpleNamespace
from typing import ClassVar

import pytest

from app.core import migrate
from tests.conftest import make_settings

SCRIPTS = Path(__file__).resolve().parents[2] / "scripts"
_path = sys.path.copy()
sys.path.insert(0, str(SCRIPTS))
try:
    import rehearsal_inside as inside
    import upgrade_rehearsal as rehearsal
finally:
    sys.path[:] = _path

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
        ("UPDATE athlete SET w = 3", "athlete.w: 2 values changed, 0 of them gone"),
        (
            "UPDATE athlete SET w = '1' WHERE id = 'A1'",
            "athlete.w: 1 values changed, 0 of them gone",
        ),
        ("UPDATE club SET name = NULL", "club.name: 1 values changed, 1 of them gone"),
        ("ALTER TABLE club DROP COLUMN name", "club.name: 1 values changed, 1 of them gone"),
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

    allowed: list[str] = []
    problems = rehearsal.compare_rows(
        before,
        rehearsal.snapshot(db),
        allow_changes=["athlete.w"],
        allow_new_rows=["club"],
        allowed=allowed,
    )

    assert problems == ["athlete.club_id: 2 values changed, 2 of them gone"]
    assert allowed == ["athlete.w: 2 values changed, 0 of them gone", "club: 1 new rows"]


def test_what_is_allowed_on_the_way_up_is_not_allowed_on_the_way_down(
    db: Path, tmp_path: Path
) -> None:
    (tmp_path / "logs").mkdir()
    version = rehearsal.Version(SCRIPTS.parent, tmp_path / "logs")
    run = rehearsal.Rehearsal(version, version, tmp_path, 1, ["athlete.w"], ["club"])
    run.before, run.files = rehearsal.snapshot(db), {}
    change(db, "UPDATE athlete SET w = NULL")
    run.compare("up", run.before, tmp_path, changes=run.allow_changes)
    run._compare_down("down", tmp_path)

    results = {c[0]: c[2] for c in run.report.checks if c[1] == "old rows and values kept"}
    assert results == {"up": True, "down": False}
    run.allow_downgrade_loss = ["athlete.w"]
    run._compare_down("named", tmp_path)
    assert [c[2] for c in run.report.checks if c[:2] == ("named", "old rows and values kept")] == [
        True
    ]


def test_a_lost_condition_and_a_changed_partial_index_are_noticed(tmp_path: Path) -> None:
    db = tmp_path / "scm.db"
    change(
        db,
        "CREATE TABLE alembic_version (version_num TEXT)",
        "CREATE TABLE t (a INTEGER, CONSTRAINT c CHECK (a IN (1, 2)))",
        "CREATE UNIQUE INDEX ix ON t (a) WHERE a = 1",
    )
    before = rehearsal.snapshot(db)
    change(
        db,
        "DROP TABLE t",
        'CREATE TABLE "t" (a INTEGER, CHECK ( "a" IN (1,2) ))',
        "CREATE UNIQUE INDEX ix ON t (a) WHERE a=1",
    )
    assert rehearsal.compare_shape(before, rehearsal.snapshot(db)) == []
    change(
        db,
        "DROP TABLE t",
        "CREATE TABLE t (a INTEGER)",
        "CREATE UNIQUE INDEX ix ON t (a) WHERE a = 2",
    )

    problems = rehearsal.compare_shape(before, rehearsal.snapshot(db))

    assert "t: condition ain(1,2) missing" in problems
    assert "t: index ix missing" in problems


def test_the_crawl_tells_refused_pages_from_broken_ones() -> None:
    class Site:
        answers: ClassVar = {"/gone": 404, "/closed": 403, "/broken": 500}

        def get(self, url: str) -> SimpleNamespace:
            links = "".join(f'<a href="{u}">x</a>' for u in self.answers) if url == "/" else ""
            return SimpleNamespace(
                status_code=self.answers.get(url, 200),
                headers={"content-type": "text/html"},
                text=links,
            )

    shown, problems, refused = rehearsal.crawl(Site())

    assert (shown, problems) == ({"/"}, ["/broken: 500"])
    assert refused == {"/gone": 404, "/closed": 403}


def test_only_a_page_the_old_version_did_show_has_to_be_shown() -> None:
    before = ({"/", "/a", "/b"}, {"/never": 404})

    problems, notes = rehearsal.judge_pages(
        before, ({"/", "/new"}, {"/a": 404, "/never": 404, "/dead": 404})
    )

    assert problems == ["/a: 404"]
    assert notes == [
        "new links that lead nowhere: /dead",
        "pages of the old version no longer linked: /b",
    ]


def test_a_value_for_an_empty_column_changes_nothing_else() -> None:
    from datetime import UTC, datetime

    from sqlalchemy import create_engine, select
    from sqlalchemy.orm import Session

    from app.core.db import Base
    from app.modules.notifications.models import Delivery

    engine = create_engine("sqlite://")
    Base.metadata.create_all(engine)
    club = Base.metadata.tables["club"]
    then = datetime(2020, 1, 1, tzinfo=UTC)
    with Session(engine) as session:
        row = {"id": "C1", "name": "One", "slug": "one", "created_at": then, "updated_at": then}
        session.execute(club.insert().values(row))
        inside._queue_letter(session, "C1")
        inside._queue_letter(session, "C1", inside.CANCELLED_TITLE, "cancelled")
        inside.fill_empty_columns(session)

        assert session.scalar(select(club.c.updated_at)).replace(tzinfo=UTC) == then
        links = dict(session.execute(select(Delivery.title, Delivery.link)).all())
        assert links[inside.QUEUED_TITLE] is None
        assert links[inside.CANCELLED_TITLE]


@pytest.mark.parametrize(
    "statement",
    [
        "CREATE VIEW v AS SELECT id FROM club",
        "CREATE TRIGGER tr AFTER INSERT ON club BEGIN DELETE FROM link; END",
        "CREATE INDEX ix_expression ON club (lower(name))",
    ],
)
def test_a_view_a_trigger_or_an_index_left_behind_is_noticed(db: Path, statement: str) -> None:
    before = rehearsal.snapshot(db)
    change(db, statement)
    problems = rehearsal.compare_shape(before, rehearsal.snapshot(db))
    assert len(problems) == 1 and problems[0].endswith("left behind")


def test_a_value_for_a_column_that_takes_only_certain_words() -> None:
    from sqlalchemy import JSON, CheckConstraint, Column, Enum, MetaData, String, Table

    table = Table(
        "t",
        MetaData(),
        Column("kind", String(8)),
        Column("state", Enum("open", "closed")),
        Column("name", String(8)),
        Column("settings", JSON),
        CheckConstraint("kind IN ('a', 'b')"),
    )
    assert [inside._made_up(c, 1) for c in table.columns] == ["a", "open", "thetic-1", {}]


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
        ([[SENT], [QUEUED, inside.CANCELLED_TITLE], [], []], 1),
        ([[SENT], [QUEUED, "news #1", "news #2"], [], []], 0),
        ([[SENT], [QUEUED, "news #1", "news #1"], [], []], 1),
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
            smtp.send_message(letter, "club@example.org")
            letter.set_content("another text\n")
            smtp.send_message(letter, "club@example.org")
    finally:
        sink.shutdown()
        sink.server_close()

    entries = [json.loads(x) for x in log.read_text("utf-8").splitlines()]
    assert [e["to"] for e in entries] == [["a@example.org"]] * 3
    letters = rehearsal.read_letters(log.read_text("utf-8").splitlines())
    assert all(letter.startswith("Лист #") for letter in letters)
    assert letters[0] == letters[1] != letters[2]  # the text counts, not the subject alone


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
        "https_proxy": "http://127.0.0.1:3128",
    }
    env = rehearsal.child_env(tmp_path, base, SCM_NOTIFY_DRY_RUN="false")

    assert env["PATH"] == "p"
    assert env["SCM_DATA_DIR"] == str(tmp_path)
    assert env["SCM_NOTIFY_DRY_RUN"] == "false"
    assert "SCM_DATABASE_URL" not in env
    assert "scm_notify_telegram_bot_token" not in env
    assert "https_proxy" not in env


def test_a_command_that_hangs_is_stopped(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    started: list[subprocess.Popen[bytes]] = []

    def start(self: object, data: Path, log: Path, *args: str) -> subprocess.Popen[bytes]:
        code = "import time; time.sleep(60)"
        started.append(subprocess.Popen([sys.executable, "-c", code]))  # noqa: S603
        return started[0]

    monkeypatch.setattr(rehearsal.Version, "start", start)
    monkeypatch.setattr(rehearsal, "COMMAND_SECONDS", 0.2)
    with pytest.raises(rehearsal.RehearsalError, match="not done"):
        rehearsal.Version(SCRIPTS.parent, tmp_path).run(tmp_path, "upgrade")
    assert started[0].poll() is not None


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
    lambda: socket.socket(type=socket.SOCK_DGRAM).sendto(b"x", ("192.0.2.1", 53)),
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
    assert log.read_text("utf-8").split() == ["smtp.example.com", *["192.0.2.1"] * 3]
    assert socket.socket.connect.__name__ == "connect"


# ---- going back ---------------------------------------------------------------------------


def test_downgrade_undoes_only_what_the_old_version_does_not_know(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A whole module and the last core revisions are taken for new; everything else
    stays, and the result can be upgraded again."""
    settings = make_settings(tmp_path)
    monkeypatch.setattr(inside, "_load", lambda: settings)
    migrate.upgrade(settings)
    found = inside.revisions()
    assert found["pending"] == []
    new = {
        "core_0017",
        "core_0018",
        "core_0022",
        "core_0023",
        "core_0024",
        "core_0025",
        "core_0026",
        "cloud_0001",
        "cloud_0002",
    }
    before = rehearsal.snapshot(tmp_path / "scm.db")

    undone = inside.downgrade_to(set(found["all"]) - new)

    assert set(undone) == new
    assert undone.index("core_0018") < undone.index("core_0017")
    assert undone.index("core_0023") < undone.index("core_0022")
    assert set(inside.revisions()["pending"]) == new
    assert "cloud_account" not in rehearsal.snapshot(tmp_path / "scm.db").rows
    migrate.upgrade(settings)
    assert rehearsal.compare_shape(before, rehearsal.snapshot(tmp_path / "scm.db")) == []
