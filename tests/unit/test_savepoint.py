"""``app.core.db.savepoint``: a savepoint that belongs to the caller's transaction, on
SQLite too; and ``after_commit`` / ``after_rollback``: what runs once the data is really
stored, or really given up.

On SQLite a plain ``session.begin_nested()`` that is the first write of its transaction
is committed for good when it is released: everybody sees what was written inside, and
the caller's rollback no longer undoes it. Every test here starts with a session that
has only read, as a request has, and looks at the database through another connection.
"""

from __future__ import annotations

import logging
import sqlite3
import threading
import time
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any

import pytest
from sqlalchemy import String, event, func, select
from sqlalchemy.exc import IntegrityError, OperationalError, PendingRollbackError
from sqlalchemy.orm import DeclarativeBase, Mapped, Session, mapped_column

from app.core.db import Database, _begin, after_commit, after_rollback, savepoint


class _Base(DeclarativeBase):  # not the application's: its tables are checked elsewhere
    pass


class Note(_Base):
    __tablename__ = "note"

    id: Mapped[int] = mapped_column(primary_key=True)
    text: Mapped[str] = mapped_column(String(20), unique=True)


@pytest.fixture
def db(tmp_path: Path) -> Iterator[Database]:
    database = Database(f"sqlite:///{(tmp_path / 'notes.db').as_posix()}")
    _Base.metadata.create_all(database.engine)
    yield database
    database.dispose()


@pytest.fixture
def session(db: Database) -> Iterator[Session]:
    """A session that has read and not written: where a request stands when it comes to
    its first savepoint."""
    s = db.session()
    assert s.scalar(select(func.count(Note.id))) == 0
    yield s
    s.close()


def _stored(db: Database) -> list[str]:
    """What is committed: the notes another connection sees."""
    with db.session() as other:
        return sorted(other.scalars(select(Note.text)))


def _mine(session: Session) -> list[str]:
    return sorted(session.scalars(select(Note.text)))


def test_the_first_write_in_a_savepoint_waits_for_the_callers_commit(
    db: Database, session: Session
) -> None:
    with savepoint(session):
        session.add(Note(text="a"))
    assert _mine(session) == ["a"] and _stored(db) == []  # written, not committed
    session.rollback()
    assert _mine(session) == [] and _stored(db) == []  # the caller's rollback undoes it

    with savepoint(session):
        session.add(Note(text="a"))
    assert _stored(db) == []
    session.commit()
    assert _stored(db) == ["a"]  # and the caller's commit keeps it


def test_blocks_one_after_another_are_one_transaction(db: Database, session: Session) -> None:
    """Rows of an import, reminders of a rule: when a later block fails and the caller
    gives the whole thing up, the earlier blocks go too."""
    with savepoint(session):
        session.add(Note(text="first"))
    with pytest.raises(RuntimeError, match="broken"), savepoint(session):
        session.add(Note(text="second"))
        session.flush()
        raise RuntimeError("broken")
    assert _mine(session) == ["first"] and _stored(db) == []
    session.rollback()
    assert _stored(db) == []


@pytest.mark.parametrize("flush", [True, False])
def test_an_exception_inside_gives_up_the_block_only(
    db: Database, session: Session, flush: bool
) -> None:
    """The caller's earlier writes, flushed or not, stay its own: uncommitted, and still
    there to commit. Without a flush in the block the refusal comes when it is left."""
    session.add(Note(text="taken"))
    session.commit()
    session.add(Note(text="earlier"))
    with pytest.raises(IntegrityError), savepoint(session):
        session.add(Note(text="inside"))
        session.add(Note(text="taken"))  # the unique index refuses it
        if flush:
            session.flush()
    assert _mine(session) == ["earlier", "taken"]  # the block is gone, the session works
    assert _stored(db) == ["taken"]  # and nothing was committed on the way
    session.add(Note(text="later"))
    session.commit()
    assert _stored(db) == ["earlier", "later", "taken"]


def test_the_block_can_give_its_writes_up_without_an_exception(
    db: Database, session: Session
) -> None:
    def row(text: str, keep: bool) -> str:
        with savepoint(session) as nested:
            session.add(Note(text=text))
            session.flush()
            if keep:
                return "kept"  # leaving the block keeps what it wrote
            nested.rollback()
            return "given up"

    assert row("a", keep=True) == "kept"
    assert row("b", keep=False) == "given up"
    assert row("c", keep=True) == "kept"
    assert _mine(session) == ["a", "c"] and _stored(db) == []
    session.commit()
    assert _stored(db) == ["a", "c"]


def test_a_savepoint_inside_a_savepoint(db: Database, session: Session) -> None:
    with savepoint(session):
        session.add(Note(text="outer"))
        with pytest.raises(IntegrityError), savepoint(session):
            session.add(Note(text="inner"))
            session.add(Note(text="outer"))
        with savepoint(session):
            session.add(Note(text="inner"))
    assert _mine(session) == ["inner", "outer"] and _stored(db) == []
    session.rollback()
    assert _stored(db) == []


def test_after_a_write_of_the_caller_it_is_a_plain_savepoint(
    db: Database, session: Session
) -> None:
    """The transaction is already open (the driver began it for the write, and it holds
    the write lock): nothing is begun twice, the savepoint joins it."""
    session.add(Note(text="before"))
    session.flush()
    sent = _statements(db)
    with savepoint(session):
        session.add(Note(text="inside"))
    assert sent[0].startswith("SAVEPOINT") and not [s for s in sent if s.startswith("BEGIN")]
    assert _stored(db) == []
    session.commit()
    assert _stored(db) == ["before", "inside"]


# ---- the write lock: taken when the block begins --------------------------------------------


def _statements(db: Database) -> list[str]:
    """What the engine sends to the database from now on (the driver's own, implicit
    ``BEGIN`` before a write is not among it)."""
    sent: list[str] = []

    def note(_conn: Any, _cursor: Any, statement: str, *_rest: Any) -> None:
        sent.append(statement)

    event.listen(db.engine, "before_cursor_execute", note)
    return sent


@pytest.fixture
def other(db: Database) -> Iterator[sqlite3.Connection]:
    """Somebody else: a connection of its own that does not wait for a lock."""
    assert db.engine.url.database
    connection = sqlite3.connect(
        db.engine.url.database, timeout=0, isolation_level=None, check_same_thread=False
    )
    yield connection
    connection.close()


def test_an_sqlite_without_returning_is_refused_at_the_start(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The application needs SQLite 3.35: better told when it starts than found out in
    the middle of an import."""
    monkeypatch.setattr(sqlite3, "sqlite_version_info", (3, 34, 1))
    monkeypatch.setattr(sqlite3, "sqlite_version", "3.34.1")
    with pytest.raises(RuntimeError, match=r"SQLite 3\.35 or newer is required.*3\.34\.1"):
        Database("sqlite://")


def test_the_statement_that_begins_is_chosen_by_the_database() -> None:
    assert _begin("sqlite") == "BEGIN IMMEDIATE"
    # PostgreSQL has a transaction from the first statement; its lock is another one (below).
    assert _begin("postgresql") is None and _begin("mysql") is None


def test_the_first_block_of_a_transaction_begins_it_with_the_write_lock(
    db: Database, session: Session
) -> None:
    sent = _statements(db)
    with savepoint(session):
        session.add(Note(text="a"))
    with savepoint(session):  # the transaction is open now
        session.add(Note(text="b"))
    assert [s for s in sent if s.startswith("BEGIN")] == ["BEGIN IMMEDIATE"]
    assert sent[0] == "BEGIN IMMEDIATE"


def test_a_block_that_reads_and_then_writes_is_not_overtaken(
    db: Database, session: Session, other: sqlite3.Connection
) -> None:
    """In WAL mode a transaction that has read cannot write any more once somebody else
    has committed: "database is locked", at once, whatever the busy timeout. The block
    holds the write lock from its start, so the other one waits its turn instead."""
    with savepoint(session):
        assert _mine(session) == []  # the block reads...
        try:
            other.execute("INSERT INTO note (text) VALUES ('theirs')")  # ...somebody writes
            overtaken = True
        except sqlite3.OperationalError:
            overtaken = False  # not now: the block has the lock
        session.add(Note(text="mine"))  # ...and the block writes
        session.flush()
    session.commit()
    assert not overtaken
    other.execute("INSERT INTO note (text) VALUES ('theirs')")  # its turn
    assert _stored(db) == ["mine", "theirs"]


def test_a_block_waits_its_turn_for_the_write_lock(
    db: Database, session: Session, other: sqlite3.Connection
) -> None:
    """Somebody else is writing when the block begins: it waits (the busy timeout of the
    application is 5 seconds) and then does its work, seeing what the other one wrote."""
    other.execute("BEGIN IMMEDIATE")
    other.execute("INSERT INTO note (text) VALUES ('theirs')")
    committing = threading.Event()

    def commit_soon() -> None:
        time.sleep(0.2)
        committing.set()
        other.execute("COMMIT")

    writer = threading.Thread(target=commit_soon)
    writer.start()
    try:
        with savepoint(session):
            assert committing.is_set()  # not before the other one was through
            assert _mine(session) == ["theirs"]
            session.add(Note(text="mine"))
        session.commit()
    finally:
        writer.join()
    assert _stored(db) == ["mine", "theirs"]


def test_a_block_that_does_not_get_the_lock_fails_before_it_starts(
    db: Database, session: Session, other: sqlite3.Connection
) -> None:
    """The lock is held for longer than the block may wait: the error comes from the
    start of the block. None of its code has run, so there is nothing half done."""
    session.connection().exec_driver_sql("PRAGMA busy_timeout=100")
    other.execute("BEGIN IMMEDIATE")
    ran = []
    with pytest.raises(OperationalError, match="database is locked"), savepoint(session):
        ran.append("the block")
    assert ran == [] and not session.in_nested_transaction()
    assert not session.info.get("scm.savepoint_marks")
    other.execute("ROLLBACK")
    with savepoint(session):  # the session goes on once the lock is free
        session.add(Note(text="later"))
    session.commit()
    assert _stored(db) == ["later"]


def test_the_text_of_a_statement_error_carries_no_bound_value(
    db: Database, session: Session
) -> None:
    """What ends up in a log or in a traceback names the statement, not the person: the
    engine hides the parameters. Also in the error a session gives when it is used on
    after a flush that was refused, which quotes the first one."""
    session.add(Note(text="Secret Surname"))
    session.commit()
    session.add(Note(text="Secret Surname"))
    with pytest.raises(IntegrityError) as refused:
        session.flush()
    assert "INSERT INTO note" in str(refused.value)
    assert "Secret Surname" not in str(refused.value)
    with pytest.raises(PendingRollbackError) as later:  # the refusal was swallowed
        session.scalar(select(func.count(Note.id)))
    assert "INSERT INTO note" in str(later.value) and "Secret" not in str(later.value)
    session.rollback()
    assert _mine(session) == ["Secret Surname"]


# ---- after the commit, after the rollback -------------------------------------------------


class Calls:
    """Functions to register, by name. ``seen`` lists the names that were called, each
    with what was committed at that moment."""

    def __init__(self, db: Database) -> None:
        self.db = db
        self.seen: list[tuple[str, list[str]]] = []

    def __call__(self, name: str) -> Callable[[], None]:
        return lambda: self.seen.append((name, _stored(self.db)))

    @property
    def names(self) -> list[str]:
        return [name for name, _stored_then in self.seen]


@pytest.fixture
def calls(db: Database, session: Session) -> Iterator[Calls]:
    yield Calls(db)
    # Nothing registered in a test outlives its transaction.
    session.rollback()
    assert not session.info.get("scm.transaction_hooks")
    assert not session.info.get("scm.savepoint_marks")


def test_after_commit_waits_for_the_outermost_commit(session: Session, calls: Calls) -> None:
    after_commit(session, calls("before"))
    with savepoint(session):
        session.add(Note(text="a"))
        after_commit(session, calls("inside"))
    assert calls.seen == []  # the release committed nothing
    after_commit(session, calls("after"))
    session.commit()
    # Once each, in the order registered, and the data was stored by then.
    assert calls.seen == [("before", ["a"]), ("inside", ["a"]), ("after", ["a"])]
    session.add(Note(text="b"))
    session.commit()
    assert len(calls.seen) == 3  # not again at the next commit


def test_a_savepoint_that_is_rolled_back_takes_what_was_registered_inside(
    session: Session, calls: Calls
) -> None:
    after_commit(session, calls("before"))
    after_rollback(session, calls("undo before"))
    with pytest.raises(IntegrityError), savepoint(session):
        after_commit(session, calls("inside"))
        after_rollback(session, calls("undo inside 1"))
        after_rollback(session, calls("undo inside 2"))
        session.add(Note(text="x"))
        session.add(Note(text="x"))
    # Given up at once, the latest first; what is outside the savepoint waits.
    assert calls.names == ["undo inside 2", "undo inside 1"]
    with savepoint(session) as nested:
        after_commit(session, calls("inside, given up by hand"))
        after_rollback(session, calls("undo by hand"))
        nested.rollback()
    assert calls.names == ["undo inside 2", "undo inside 1", "undo by hand"]
    session.commit()
    assert calls.names[3:] == ["before"]  # the commit drops "undo before"


def test_a_rollback_of_the_transaction_takes_everything(session: Session, calls: Calls) -> None:
    after_commit(session, calls("before"))
    after_rollback(session, calls("undo before"))
    with savepoint(session):
        session.add(Note(text="a"))
        after_commit(session, calls("inside"))
        after_rollback(session, calls("undo inside"))  # the savepoint was released...
    session.rollback()
    # ...and still its writes are gone with the transaction.
    assert calls.names == ["undo inside", "undo before"]
    session.commit()
    assert len(calls.seen) == 2  # nothing is left for a later commit

    # A session that is closed without a commit gave its work up too.
    after_commit(session, calls("never"))
    after_rollback(session, calls("undo at close"))
    session.add(Note(text="b"))
    session.flush()
    session.close()
    assert calls.names[2:] == ["undo at close"]


def test_savepoints_inside_savepoints(session: Session, calls: Calls) -> None:
    with pytest.raises(RuntimeError), savepoint(session):
        after_commit(session, calls("outer"))
        after_rollback(session, calls("undo outer"))
        with savepoint(session):
            after_commit(session, calls("inner"))
            after_rollback(session, calls("undo inner"))
        raise RuntimeError("the outer one fails after the inner one was released")
    assert calls.names == ["undo inner", "undo outer"]

    with savepoint(session):
        after_commit(session, calls("outer kept"))
        with savepoint(session) as inner:
            after_commit(session, calls("inner given up"))
            inner.rollback()
        with savepoint(session):
            after_commit(session, calls("inner kept"))
    session.commit()
    assert calls.names[2:] == ["outer kept", "inner kept"]


def test_a_commit_or_a_rollback_from_inside_a_savepoint_ends_it_all(
    session: Session, calls: Calls
) -> None:
    """Somebody commits or rolls the session back while a savepoint is open: that is the
    end of the transaction, not the release of a savepoint."""
    with savepoint(session):
        session.add(Note(text="a"))
        after_commit(session, calls("inside"))
        after_rollback(session, calls("undo"))
        session.commit()
    assert calls.seen == [("inside", ["a"])]
    with savepoint(session):
        session.add(Note(text="b"))
        after_commit(session, calls("inside"))
        after_rollback(session, calls("undo"))
        session.rollback()
    assert calls.seen[1:] == [("undo", ["a"])]


def test_registered_before_a_transaction_it_belongs_to_the_next_one(
    db: Database, calls: Calls
) -> None:
    with db.session() as fresh:  # nothing read, nothing written: no transaction yet
        after_commit(fresh, calls("told"))
        fresh.rollback()  # of nothing
        assert calls.seen == []
        fresh.add(Note(text="a"))
        fresh.commit()
        assert calls.seen == [("told", ["a"])]


def test_what_an_after_commit_function_registers_is_dropped(session: Session, calls: Calls) -> None:
    """The transaction is committed: nothing is left to roll back, and nothing more to
    commit. A function that registers another one on the same session gets neither."""

    def careless() -> None:
        after_rollback(session, calls("undo, although it was committed"))
        after_commit(session, calls("late"))

    session.add(Note(text="a"))
    after_commit(session, careless)
    after_commit(session, calls("told"))
    session.commit()
    assert calls.names == ["told"]
    session.add(Note(text="b"))
    session.commit()
    session.rollback()
    assert calls.names == ["told"]  # not at the next commit or rollback either


def test_a_function_that_fails_is_logged_and_stops_nothing(
    db: Database,
    session: Session,
    calls: Calls,
    caplog: pytest.LogCaptureFixture,
) -> None:
    def broken() -> None:
        raise RuntimeError("no disk")

    session.add(Note(text="a"))
    after_commit(session, broken)
    after_commit(session, calls("after the broken one"))
    with caplog.at_level(logging.ERROR, logger="app.core.db"):
        session.commit()
    assert _stored(db) == ["a"] and calls.names == ["after the broken one"]
    assert any("after the commit failed" in r.getMessage() for r in caplog.records)
