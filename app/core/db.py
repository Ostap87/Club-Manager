"""Database engine, declarative base, common column mixins and session handling; the
savepoint that is safe on SQLite and what runs after a commit or a rollback."""

from __future__ import annotations

import logging
import sqlite3
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from datetime import UTC, datetime, timedelta
from typing import Any

from sqlalchemy import (
    ColumnElement,
    DateTime,
    Engine,
    ForeignKey,
    MetaData,
    String,
    create_engine,
    event,
    make_url,
)
from sqlalchemy.orm import (
    DeclarativeBase,
    Mapped,
    ORMExecuteState,
    Session,
    SessionTransaction,
    mapped_column,
    sessionmaker,
)

from app.core.ids import new_id

log = logging.getLogger(__name__)

NAMING_CONVENTION = {
    "ix": "ix_%(column_0_label)s",
    "uq": "uq_%(table_name)s_%(column_0_name)s",
    "ck": "ck_%(table_name)s_%(constraint_name)s",
    "fk": "fk_%(table_name)s_%(column_0_name)s_%(referred_table_name)s",
    "pk": "pk_%(table_name)s",
}


def utcnow() -> datetime:
    return datetime.now(UTC)


def lately(column: Any, window: timedelta, now: datetime) -> ColumnElement[bool]:
    """Rows of the last ``window``, for a limit ("not more than N in an hour"). Not those of
    a clock that was far ahead: they would keep the limit reached until their day comes. A
    clock put back by less than ``window`` still counts what was done before it."""
    found: ColumnElement[bool] = column.between(now - window, now + window)
    return found


class Base(DeclarativeBase):
    metadata = MetaData(naming_convention=NAMING_CONVENTION)


class IdMixin:
    id: Mapped[str] = mapped_column(String(26), primary_key=True, default=new_id)


class TimestampMixin:
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utcnow, onupdate=utcnow
    )


class ActorMixin:
    created_by: Mapped[str | None] = mapped_column(String(26), nullable=True)
    updated_by: Mapped[str | None] = mapped_column(String(26), nullable=True)


class SoftDeleteMixin:
    deleted_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    deleted_by: Mapped[str | None] = mapped_column(String(26), nullable=True)


class TenantMixin:
    club_id: Mapped[str] = mapped_column(
        String(26), ForeignKey("club.id", ondelete="RESTRICT"), index=True
    )


class BusinessModel(IdMixin, TimestampMixin, ActorMixin, SoftDeleteMixin, TenantMixin):
    """Mixin set every tenant-scoped business entity uses. Audited automatically."""

    __audited__ = True


# The oldest SQLite the application runs on: statements with RETURNING (3.35, March
# 2021). Python 3.12 from python.org, from uv and in the Docker image brings a newer one.
MIN_SQLITE = (3, 35, 0)


def _sqlite_pragmas(dbapi_conn: Any, _record: Any) -> None:
    cur = dbapi_conn.cursor()
    cur.execute("PRAGMA foreign_keys=ON")
    cur.execute("PRAGMA journal_mode=WAL")
    cur.execute("PRAGMA synchronous=NORMAL")
    cur.execute("PRAGMA busy_timeout=5000")
    cur.close()


# How long a statement waits for a lock of another transaction, in milliseconds.
LOCK_WAIT = 5000
# The number of the advisory lock of ``begin_write``: any, but always the same.
WRITE_LOCK = 1_500_017


def _postgres_settings(dbapi_conn: Any, _record: Any) -> None:
    with dbapi_conn.cursor() as cur:
        cur.execute(f"SET lock_timeout = {int(LOCK_WAIT)}")
    dbapi_conn.commit()  # a rollback would take the setting back


# How many connections stay open between requests, for the next busy moment. A new one reads
# the whole schema first.
KEPT_CONNECTIONS = 40


def _pool(url: str) -> dict[str, Any]:
    """How many connections there may be. A request keeps its connection from the first query
    to the end of the answer, but not its thread: each dependency and the page itself wait
    for a free thread again. With fewer connections than requests, every thread can come to
    wait for a connection while those who hold one wait for a thread, and the whole program
    stands still until the wait times out. (So can requests that open a second session.)

    SQLite: nobody ever waits for a connection; it is an open file, and writers queue for
    the lock of the database in any case. A server database has a limit of its own: there
    are fewer, and whoever gets none is told soon."""
    if url.startswith("sqlite"):
        return {"pool_size": KEPT_CONNECTIONS, "max_overflow": -1}
    return {"pool_size": 20, "max_overflow": 60, "pool_timeout": 5}


class Database:
    def __init__(self, url: str) -> None:
        self.url = url
        # The text of a statement error (in a log, in the traceback of an unhandled
        # failure) names the statement and not the values bound into it: those are
        # people's data.
        kwargs: dict[str, Any] = {"hide_parameters": True}
        if url.startswith("sqlite"):
            if sqlite3.sqlite_version_info < MIN_SQLITE:
                need = ".".join(str(n) for n in MIN_SQLITE[:2])
                raise RuntimeError(
                    f"SQLite {need} or newer is required; this Python is built with "
                    f"SQLite {sqlite3.sqlite_version}"
                )
            kwargs["connect_args"] = {"check_same_thread": False}
        if make_url(url).database not in (None, "", ":memory:"):  # in memory: one connection
            kwargs.update(_pool(url))
        self.engine: Engine = create_engine(url, **kwargs)
        if url.startswith("sqlite"):
            event.listen(self.engine, "connect", _sqlite_pragmas)
        elif url.startswith("postgresql"):
            event.listen(self.engine, "connect", _postgres_settings)
        self.session_factory = sessionmaker(bind=self.engine, expire_on_commit=False)

    def session(self) -> Session:
        return self.session_factory()

    def dispose(self) -> None:
        self.engine.dispose()


_db: Database | None = None


def init_db(url: str) -> Database:
    global _db
    if _db is not None:
        _db.dispose()
    _db = Database(url)
    return _db


def get_db() -> Database:
    if _db is None:
        raise RuntimeError("Database not initialised")
    return _db


def _begin(dialect: str) -> str | None:
    """The statement ``savepoint`` begins a transaction with on this database, when none
    is open; ``None`` where the driver begins one by itself (PostgreSQL: a transaction
    is open from the first statement, and a savepoint inside it is what it should be)."""
    return "BEGIN IMMEDIATE" if dialect == "sqlite" else None


def begin_write(session: Session) -> None:
    """Begin the transaction that is going to write, before anything is read for it: with
    the write lock, unless this transaction has it already (see ``savepoint``). What is read
    after it stays true until the commit: a limit, a stock, "nobody answered yet".

    SQLite has one write lock for the whole database. PostgreSQL locks rows one by one, so
    two requests would both read "not there yet" and both write: there the callers of this
    function wait for one another by an advisory lock of the database, which goes with the
    transaction. Whoever writes without asking for it does not wait. It is waited for as
    long as on SQLite (``LOCK_WAIT``)."""
    _forget_read(session)  # read before the lock: somebody may have changed it since
    connection = session.connection()
    if connection.dialect.name == "postgresql":
        connection.exec_driver_sql(f"SELECT pg_advisory_xact_lock({WRITE_LOCK})")
        return
    begin = _begin(connection.dialect.name)
    if begin is not None:
        raw = connection.connection.dbapi_connection
        if raw is not None and not raw.in_transaction:
            connection.exec_driver_sql(begin)


@contextmanager
def savepoint(session: Session) -> Iterator[SessionTransaction]:
    """``session.begin_nested()`` that keeps its promise on SQLite too. The only way to
    open a savepoint in the application (``tests/unit/test_architecture.py`` checks).

    The SQLite driver begins a transaction only before the first write. A savepoint that
    comes before any write then stands alone, and releasing it commits for good: what
    was written inside is visible to everybody and survives the caller's rollback. So a
    transaction is begun first, and the caller's commit or rollback decides, as on
    PostgreSQL.

    It is begun with the write lock (``BEGIN IMMEDIATE``). In WAL mode a transaction
    that has read and then writes fails at once with "database is locked" when another
    connection committed in between (its snapshot is stale; ``busy_timeout`` does not
    wait for that). A savepoint is opened in order to write, so the block takes the
    write lock at its start and waits its turn there, for ``busy_timeout`` at most: when
    the lock does not come, the error is raised before any of the block's code has run.
    Inside a transaction that is open already (the caller has written: the driver began
    it, and it holds the lock) nothing is begun: the savepoint joins it.

    Leaving the block keeps what it wrote (inside the caller's transaction); an
    exception inside rolls back to the savepoint only and goes on to the caller. The
    block gets the savepoint itself, to give its writes up without an exception:
    ``nested.rollback()``, then leave the block as usual."""
    begin_write(session)
    with session.begin_nested() as nested:
        yield nested


# ---- after the commit, after the rollback -------------------------------------------------
#
# What must happen only once the data is really stored (tell subscribers, remove a
# replaced file) or only when it is not (remove a file written for a row that was given
# up). SQLAlchemy's own ``after_commit`` event is not that moment: it also fires when a
# savepoint is released, while nothing is committed yet, and ``after_rollback`` fires
# for the rollback of any savepoint of the session. So nothing in the application
# listens to those events itself; it registers a function here.

_HOOKS = "scm.transaction_hooks"  # session.info: [(when, function)] in the order registered
_MARKS = "scm.savepoint_marks"  # session.info: [(open savepoint, hooks registered before it)]
_COMMIT, _ROLLBACK = "commit", "rollback"
Hook = Callable[[], object]


def after_commit(session: Session, fn: Hook) -> None:
    """Call ``fn()`` once, when the outermost transaction of ``session`` is committed:
    the data is stored, and other sessions see it. Releasing a savepoint is not a
    commit. ``fn`` is dropped, never called, when the transaction is rolled back (or the
    session closed), and also when the savepoint it was registered in is rolled back.

    Functions run in the order they were registered; one that raises is logged and does
    not stop the others or the caller. They must not use ``session`` (it is between
    transactions); a subscriber opens a session of its own. What such a function
    registers on ``session`` itself, for the commit or for the rollback, is dropped and
    never called. Registered while the session has no transaction open, the function
    belongs to its next one."""
    session.info.setdefault(_HOOKS, []).append((_COMMIT, fn))


def after_rollback(session: Session, fn: Hook) -> None:
    """Call ``fn()`` once, when what the caller is writing now is given up: the
    savepoint ``fn`` was registered in is rolled back, or the whole transaction is (a
    session closed without a commit counts). ``fn`` is dropped when the outermost
    transaction commits. For undoing what a rollback does not undo by itself: a file
    written for a row. The latest registered runs first; one that raises is logged."""
    session.info.setdefault(_HOOKS, []).append((_ROLLBACK, fn))


def _run(hooks: list[tuple[str, Hook]], when: str) -> None:
    for kind, fn in hooks:
        if kind != when:
            continue
        try:
            fn()
        except Exception:
            log.exception("A function registered for after the %s failed", when)


def _savepoint_begun(session: Session, transaction: SessionTransaction) -> None:
    if transaction.nested:
        marks = session.info.setdefault(_MARKS, [])
        marks.append((transaction, len(session.info.get(_HOOKS, ()))))


def _session_committed(session: Session) -> None:
    released = session.get_nested_transaction()
    if released is not None:
        # A savepoint is released, nothing is committed: what was registered inside it
        # now waits for whatever encloses it.
        marks = session.info.get(_MARKS, [])
        marks[:] = [mark for mark in marks if mark[0] is not released]
        return
    session.info.pop(_MARKS, None)
    _run(session.info.pop(_HOOKS, []), _COMMIT)
    # What a function registered meanwhile belongs to no transaction: this one is
    # committed, and its end, which comes next, must not take it for a rollback.
    session.info.pop(_HOOKS, None)


def _transaction_ended(session: Session, transaction: SessionTransaction) -> None:
    """A savepoint that ends with its mark still there was not released: it was rolled
    back (or the session was closed), and so was everything registered since it began.
    The outermost transaction that ends with functions still waiting was not committed
    either: a commit takes them all before the transaction ends."""
    if transaction.nested:
        marks = session.info.get(_MARKS, [])
        for at, (savepoint_, registered_before) in enumerate(marks):
            if savepoint_ is transaction:
                del marks[at:]
                hooks = session.info.get(_HOOKS, [])
                undone = hooks[registered_before:]
                del hooks[registered_before:]
                _run(undone[::-1], _ROLLBACK)
                break
    elif transaction.parent is None:
        session.info.pop(_MARKS, None)
        _run(session.info.pop(_HOOKS, [])[::-1], _ROLLBACK)


# ---- what one request reads again and again ----------------------------------------------

_READ = "scm.read_once"  # session.info: {key: what was read}; only in the session of a request


def read_once[T](session: Session, key: tuple[object, ...], read: Callable[[], T]) -> T:
    """``read()``, asked once a request for one ``key``: the switches of the functions, the
    athletes of an account, a preference are needed by the page, its menu and each of its
    cards. Only in the session of a request (``one_request``), which is short; elsewhere,
    and while the session holds changes that are not written yet, it is read every time.
    Whatever is written, committed or rolled back in the session forgets all of it, and so
    does the write lock (``begin_write``).

    Not for a decision that must see what another request wrote meanwhile: that one is read
    under its lock."""
    kept: dict[tuple[object, ...], Any] | None = session.info.get(_READ)
    if kept is None or session.new or session.dirty or session.deleted:
        return read()
    if key not in kept:
        found = read()
        kept[key] = found
        return found
    value: T = kept[key]
    return value


def one_request(session: Session) -> Session:
    """Say that ``session`` serves one request and is closed after it (``read_once``)."""
    session.info[_READ] = {}
    return session


def _forget_read(session: Session, *_: object) -> None:
    kept = session.info.get(_READ)
    if kept:
        kept.clear()


def _statement(state: ORMExecuteState) -> None:
    if state.is_update or state.is_delete or state.is_insert:
        _forget_read(state.session)


event.listen(Session, "after_flush", _forget_read)
event.listen(Session, "do_orm_execute", _statement)
event.listen(Session, "after_transaction_end", _forget_read)
event.listen(Session, "after_transaction_create", _savepoint_begun)
event.listen(Session, "after_commit", _session_committed)
event.listen(Session, "after_transaction_end", _transaction_ended)


def get_session() -> Iterator[Session]:
    """FastAPI dependency: one session per request, committed by services explicitly."""
    session = one_request(get_db().session())
    try:
        yield session
    finally:
        session.close()
