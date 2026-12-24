"""portal: an athlete has one own account at most

Revision ID: portal_0002
Revises: portal_0001
Create Date: 2026-12-24 12:00:00

A partial unique index over the live ``self`` links of an athlete: the second line behind
the check in the service. No table is rebuilt and no row is changed.

A database where an athlete has two live own accounts already (1.4.0 allowed that) cannot
take the index, and which of the accounts is the right one is for the staff to say, not
for a migration. There the upgrade leaves the index out and says so in the log; nothing is
deleted or ended. The check in the service works without the index, and the page «Доступ
до особистого кабінету» of such an athlete marks the extra accounts. Once they are closed,
the index is made by ``python -m alembic downgrade portal@portal_0001`` and
``python -m alembic upgrade heads`` (both touch this index only).
"""

import logging
from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "portal_0002"
down_revision: str | Sequence[str] | None = "portal_0001"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

TABLE = "portal_link"
INDEX = "ux_portal_link_self"
LIVE_SELF = "relation = 'self' AND ended_at IS NULL AND deleted_at IS NULL"
log = logging.getLogger("alembic.runtime.migration")


def upgrade() -> None:
    doubled = (
        op.get_bind()
        .execute(
            sa.text(
                f"SELECT COUNT(*) FROM (SELECT athlete_id FROM {TABLE} WHERE {LIVE_SELF} "  # noqa: S608
                "GROUP BY athlete_id HAVING COUNT(*) > 1) AS doubled"
            )
        )
        .scalar()
    )
    if doubled:
        log.warning(
            "portal_0002: %s athlete(s) have more than one own cabinet account; the unique "
            "index %s is left out. Close the extra accounts on the athlete's cabinet access "
            "page, then downgrade the portal branch to portal_0001 and upgrade again.",
            doubled,
            INDEX,
        )
        return
    op.create_index(
        INDEX,
        TABLE,
        ["athlete_id"],
        unique=True,
        sqlite_where=sa.text(LIVE_SELF),
        postgresql_where=sa.text(LIVE_SELF),
    )


def downgrade() -> None:
    op.drop_index(INDEX, table_name=TABLE, if_exists=True)
