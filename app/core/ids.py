"""ULID primary keys: time-sortable, URL-safe, portable across SQLite and PostgreSQL."""

from ulid import ULID


def new_id() -> str:
    return str(ULID())
