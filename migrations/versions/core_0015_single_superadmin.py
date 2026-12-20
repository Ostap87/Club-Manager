"""exactly one super-administrator (owner's decision, 19.12.2026)

A partial unique index on ``user.is_superadmin`` limited to the flagged rows: the database
holds at most one super-administrator, the installation's owner. A coach may still be given
an ordinary administrator's powers (``user_club.admin_rights``).

The migration does not choose between people: when more than one user is flagged it stops
and says how many, and the owner clears the flag of the others by hand before running it
again. The downgrade drops the index.

Revision ID: core_0015
Revises: core_0014
Create Date: 2026-12-19 12:00:00
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "core_0015"
down_revision: str | Sequence[str] | None = "core_0014"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

INDEX = "uq_user_single_superadmin"
WHERE = sa.text("is_superadmin")

user = sa.table("user", sa.column("id", sa.String), sa.column("is_superadmin", sa.Boolean))


def count_flagged() -> sa.Select[tuple[int]]:
    """How many users carry the super-administrator's flag."""
    return sa.select(sa.func.count()).select_from(user).where(user.c.is_superadmin.is_(True))


def too_many_message(count: int) -> str:
    return (
        f"core_0015: {count} users are marked as the super-administrator "
        '(column "user".is_superadmin); exactly one is allowed, the installation\'s owner. '
        "Nothing was changed. Decide which account stays the super-administrator, set "
        "is_superadmin to false for every other one (an ordinary administrator keeps the "
        "role admin in user_club), then run the migration again."
    )


def create_index() -> None:
    """The index, as ``app.core.models.User`` declares it (one statement for both
    dialects; tests/api/test_single_superadmin.py compiles it for PostgreSQL)."""
    op.create_index(
        INDEX,
        "user",
        ["is_superadmin"],
        unique=True,
        sqlite_where=WHERE,
        postgresql_where=WHERE,
    )


def upgrade() -> None:
    count = int(op.get_bind().execute(count_flagged()).scalar_one())
    if count > 1:
        raise RuntimeError(too_many_message(count))
    create_index()


def downgrade() -> None:
    op.drop_index(INDEX, table_name="user")
