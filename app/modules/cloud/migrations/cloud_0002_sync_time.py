"""Do not present a legacy scheduler tick as a successful file transfer."""

from alembic import op

revision = "cloud_0002"
down_revision = "cloud_0001"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("UPDATE cloud_account SET last_sync_at = NULL WHERE last_sync_at IS NOT NULL")


def downgrade() -> None:
    """The old scheduler repopulates the timestamp on its next run."""
