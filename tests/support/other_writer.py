"""Another connection to the database of the running application, as another request has:
does it get the write lock (``app.core.db.begin_write``), and what if it keeps it?"""

from __future__ import annotations

from types import TracebackType

from sqlalchemy import create_engine
from sqlalchemy.exc import OperationalError
from sqlalchemy.pool import NullPool

from app.core.db import WRITE_LOCK, get_db


class OtherWriter:
    """``wait``: for how many seconds a statement waits for somebody else's lock."""

    def __init__(self, wait: float = 0) -> None:
        url = get_db().url
        self.sqlite = url.startswith("sqlite")
        # On PostgreSQL 0 would be "without end".
        options = {"options": f"-c lock_timeout={int(wait * 1000) or 1}"}
        self.engine = create_engine(
            url,
            poolclass=NullPool,
            isolation_level="AUTOCOMMIT",
            connect_args=(
                {"timeout": wait, "check_same_thread": False} if self.sqlite else options
            ),
        )
        self.connection = self.engine.connect()

    def run(self, sql: str) -> None:
        self.connection.exec_driver_sql(sql)

    def take(self) -> bool:
        """The write lock, kept until ``leave``; False when somebody else has it."""
        if self.sqlite:
            try:
                self.run("BEGIN IMMEDIATE")
            except OperationalError:
                return False
            return True
        self.run("BEGIN")
        try:
            self.run(f"SELECT pg_advisory_xact_lock({WRITE_LOCK})")
        except OperationalError:
            self.leave()
            return False
        return True

    def leave(self) -> None:
        self.run("ROLLBACK")

    def __enter__(self) -> OtherWriter:
        return self

    def __exit__(
        self,
        kind: type[BaseException] | None,
        error: BaseException | None,
        trace: TracebackType | None,
    ) -> None:
        self.connection.close()
        self.engine.dispose()


def write_lock_is_free() -> bool:
    """Could another request write right now? Asked without waiting."""
    with OtherWriter() as other:
        free = other.take()
        if free:
            other.leave()
        return free
