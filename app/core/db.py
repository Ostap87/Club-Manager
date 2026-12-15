"""Database engine, declarative base, common column mixins and session handling."""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
from datetime import UTC, datetime
from typing import Any

from sqlalchemy import DateTime, Engine, ForeignKey, MetaData, String, create_engine, event
from sqlalchemy.orm import (
    DeclarativeBase,
    Mapped,
    Session,
    SessionTransaction,
    mapped_column,
    sessionmaker,
)

from app.core.ids import new_id

NAMING_CONVENTION = {
    "ix": "ix_%(column_0_label)s",
    "uq": "uq_%(table_name)s_%(column_0_name)s",
    "ck": "ck_%(table_name)s_%(constraint_name)s",
    "fk": "fk_%(table_name)s_%(column_0_name)s_%(referred_table_name)s",
    "pk": "pk_%(table_name)s",
}


def utcnow() -> datetime:
    return datetime.now(UTC)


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


def _sqlite_pragmas(dbapi_conn: Any, _record: Any) -> None:
    cur = dbapi_conn.cursor()
    cur.execute("PRAGMA foreign_keys=ON")
    cur.execute("PRAGMA journal_mode=WAL")
    cur.execute("PRAGMA synchronous=NORMAL")
    cur.execute("PRAGMA busy_timeout=5000")
    cur.close()


class Database:
    def __init__(self, url: str) -> None:
        self.url = url
        kwargs: dict[str, Any] = {}
        if url.startswith("sqlite"):
            kwargs["connect_args"] = {"check_same_thread": False}
        self.engine: Engine = create_engine(url, **kwargs)
        if url.startswith("sqlite"):
            event.listen(self.engine, "connect", _sqlite_pragmas)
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


@contextmanager
def savepoint(session: Session) -> Iterator[SessionTransaction]:
    """``session.begin_nested()`` that keeps its promise on SQLite too. The only way to
    open a savepoint in the application (``tests/unit/test_architecture.py`` checks).

    The SQLite driver begins a transaction only before the first write. A savepoint that
    comes before any write then stands alone, and releasing it commits for good: what
    was written inside is visible to everybody and survives the caller's rollback. So a
    transaction is begun first, and the caller's commit or rollback decides, as on
    PostgreSQL.

    Leaving the block keeps what it wrote (inside the caller's transaction); an
    exception inside rolls back to the savepoint only and goes on to the caller. The
    block gets the savepoint itself, to give its writes up without an exception:
    ``nested.rollback()``, then leave the block as usual."""
    connection = session.connection()
    if connection.dialect.name == "sqlite":
        raw = connection.connection.dbapi_connection
        if raw is not None and not raw.in_transaction:
            connection.exec_driver_sql("BEGIN")
    with session.begin_nested() as nested:
        yield nested


def get_session() -> Iterator[Session]:
    """FastAPI dependency: one session per request, committed by services explicitly."""
    session = get_db().session()
    try:
        yield session
    finally:
        session.close()
