"""membership: the number of trainings of a membership

A membership gets its own number of trainings (a snapshot of the plan's number, like the
price) and the trainings used before the club started to count them. Memberships that
exist already take the number of their plan; how many of them are used is not stored:
it is counted from the attendance marks inside the membership's term.

Revision ID: membership_0002
Revises: membership_0001
Create Date: 2026-12-15 18:30:00
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "membership_0002"
down_revision: str | Sequence[str] | None = "membership_0001"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

# Plain SQL that SQLite and PostgreSQL both run. Deleted memberships get the number
# too: they may be restored from the trash.
COPY_PLAN_SESSIONS = """
UPDATE membership
SET sessions_total = (
    SELECT p.sessions_count FROM membership_plan p WHERE p.id = membership.plan_id
)
WHERE sessions_total IS NULL
"""


def copy_plan_sessions(bind: sa.Connection) -> None:
    bind.execute(sa.text(COPY_PLAN_SESSIONS))


def upgrade() -> None:
    op.add_column("membership", sa.Column("sessions_total", sa.Integer(), nullable=True))
    op.add_column(
        "membership",
        sa.Column("sessions_before", sa.Integer(), nullable=False, server_default="0"),
    )
    copy_plan_sessions(op.get_bind())


def downgrade() -> None:
    op.drop_column("membership", "sessions_before")
    op.drop_column("membership", "sessions_total")
