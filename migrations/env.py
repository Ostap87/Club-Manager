from __future__ import annotations

from logging.config import fileConfig

from alembic import context
from sqlalchemy import Connection, engine_from_config, pool

import app.core.models  # noqa: F401  (registers core tables)
from app.core.db import Base

config = context.config
if config.config_file_name is not None and not config.attributes.get("no_logging"):
    fileConfig(config.config_file_name, disable_existing_loggers=False)

# Module models are imported by registry.load() in app.core.migrate.alembic_config.
target_metadata = Base.metadata


def run_migrations_offline() -> None:
    context.configure(
        url=config.get_main_option("sqlalchemy.url"),
        target_metadata=target_metadata,
        literal_binds=True,
        render_as_batch=True,
    )
    with context.begin_transaction():
        context.run_migrations()


def run_migrations_online() -> None:
    connectable = engine_from_config(
        config.get_section(config.config_ini_section, {}),
        prefix="sqlalchemy.",
        poolclass=pool.NullPool,
    )
    with connectable.connect() as connection:
        sqlite = connection.dialect.name == "sqlite"
        if sqlite:
            # Batch mode rebuilds tables (copy, DROP, rename). With foreign keys on, the
            # DROP cascades to every ON DELETE CASCADE child, so keep them off while
            # migrating (SQLite's documented procedure) and check integrity afterwards.
            connection.exec_driver_sql("PRAGMA foreign_keys=OFF")
            # End the implicit transaction so Alembic owns (and commits) its own one.
            connection.commit()
        context.configure(
            connection=connection,
            target_metadata=target_metadata,
            # Batch mode lets ALTER TABLE work on SQLite; harmless on PostgreSQL.
            render_as_batch=True,
            compare_type=True,
        )
        with context.begin_transaction():
            context.run_migrations()
            if sqlite:
                _check_foreign_keys(connection)


def _check_foreign_keys(connection: Connection) -> None:
    rows = connection.exec_driver_sql("PRAGMA foreign_key_check").fetchall()
    if rows:
        tables = sorted({f"{r[0]} -> {r[2]}" for r in rows})
        raise RuntimeError(
            f"Foreign key check failed after migration ({len(rows)} rows): " + ", ".join(tables)
        )


if context.is_offline_mode():
    run_migrations_offline()
else:
    run_migrations_online()
