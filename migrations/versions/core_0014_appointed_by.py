"""who appointed a member of the staff (owner's decision Q2-6)

``user_club.appointed_by``: the person whose invitation brought the member to the club. A
coach manages (narrows, removes) only the helpers he appointed himself; the administrator
sees who appointed whom.

Existing memberships are filled from the accepted invitations of the staff. The downgrade
drops the column.

Revision ID: core_0014
Revises: core_0013
Create Date: 2026-12-18 18:00:00
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "core_0014"
down_revision: str | Sequence[str] | None = "core_0013"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

user_club = sa.table(
    "user_club",
    sa.column("user_id", sa.String),
    sa.column("club_id", sa.String),
    sa.column("appointed_by", sa.String),
)
invitation = sa.table(
    "invitation",
    sa.column("club_id", sa.String),
    sa.column("role", sa.String),
    sa.column("created_by", sa.String),
    sa.column("accepted_user_id", sa.String),
)


def upgrade() -> None:
    with op.batch_alter_table("user_club") as batch:
        batch.add_column(sa.Column("appointed_by", sa.String(length=26), nullable=True))
    conn = op.get_bind()
    rows = conn.execute(
        sa.select(
            invitation.c.accepted_user_id, invitation.c.club_id, invitation.c.created_by
        ).where(
            invitation.c.accepted_user_id.is_not(None),
            invitation.c.created_by.is_not(None),
            invitation.c.role.in_(("admin", "coach")),
        )
    ).all()
    for user_id, club_id, created_by in rows:
        conn.execute(
            user_club.update()
            .where(user_club.c.user_id == user_id, user_club.c.club_id == club_id)
            .values(appointed_by=created_by)
        )


def downgrade() -> None:
    with op.batch_alter_table("user_club") as batch:
        batch.drop_column("appointed_by")
