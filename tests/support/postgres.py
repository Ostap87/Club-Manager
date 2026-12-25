"""The same tests on a real PostgreSQL server.

Without ``--test-database`` (or the variable ``SCM_TEST_DATABASE``) nothing here does
anything and the tests use SQLite. With it, for example::

    pytest --test-database "$(bash scripts/postgres_for_tests.sh start)" tests/api

every process migrates one database of its own from nothing (the template), and every test
gets a fresh copy of it, dropped when the test ends. So processes may share a server.

Tests ask for a database by copying the file of ``template_db`` to ``data_dir/scm.db``. On
PostgreSQL that file only holds ``MARK``, and ``make_settings`` sees by it that the folder
wants a copy of the template. A test that builds a SQLite file itself keeps it.

A test about SQLite alone is marked ``@pytest.mark.sqlite_only("why")``.
"""

from __future__ import annotations

import os
from pathlib import Path
from uuid import uuid4

from sqlalchemy import Engine, create_engine, text
from sqlalchemy.engine import URL, make_url
from sqlalchemy.pool import NullPool

OPTION = "--test-database"
VARIABLE = "SCM_TEST_DATABASE"
MARK = b"a copy of the PostgreSQL template of this test run"


class Server:
    """The server of the run and the databases this process made on it."""

    def __init__(self, url: str) -> None:
        self.url: URL = make_url(url)
        if self.url.get_backend_name() != "postgresql":
            raise ValueError("only a postgresql+psycopg:// address")
        self.admin: Engine = create_engine(
            self.url, isolation_level="AUTOCOMMIT", poolclass=NullPool
        )
        self.run = f"scmtest_{os.getpid()}_{uuid4().hex[:8]}"
        self.template = f"{self.run}_template"
        self._folders: dict[Path, str] = {}

    def address(self, name: str) -> str:
        return self.url.set(database=name).render_as_string(hide_password=False)

    def _run(self, *statements: str) -> None:
        with self.admin.connect() as connection:
            for statement in statements:
                connection.execute(text(statement))

    def empty(self) -> str:
        """The address of a new database with nothing in it, for a test of migrations."""
        name = f"{self.run}_{uuid4().hex[:8]}"
        self._run(f'CREATE DATABASE "{name}"')
        self._folders[Path(name)] = name
        return self.address(name)

    def make_template(self) -> str:
        self._run(f'CREATE DATABASE "{self.template}"')
        return self.address(self.template)

    def wanted(self, data_dir: Path) -> bool:
        file = data_dir / "scm.db"
        return file.is_file() and file.stat().st_size == len(MARK) and file.read_bytes() == MARK

    def of(self, data_dir: Path) -> str:
        """The address of the folder's own copy of the template; the same one each time."""
        name = self._folders.get(data_dir)
        if name is None:
            name = f"{self.run}_{uuid4().hex[:8]}"
            self._run(f'CREATE DATABASE "{name}" TEMPLATE "{self.template}" STRATEGY FILE_COPY')
            self._folders[data_dir] = name
        return self.address(name)

    def drop_copies(self) -> None:
        names, self._folders = list(self._folders.values()), {}
        self._run(*(f'DROP DATABASE IF EXISTS "{name}" WITH (FORCE)' for name in names))

    def close(self) -> None:
        self.drop_copies()
        self._run(f'DROP DATABASE IF EXISTS "{self.template}" WITH (FORCE)')


server: Server | None = None


def use(url: str) -> None:
    global server
    server = Server(url) if url else None
