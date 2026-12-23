"""how long the change log is kept (owner's decision, 23.12.2026)

* ``audit_log.important``: the class of an entry, decided when it is written
  (``app.core.audit.kinds.is_important``). The entries of before get theirs here, by the
  same rule as it was on this day: by the action, else by the table the entry is about.
* ``audit_removal``: the entries being removed right now. Filled and emptied in one
  transaction by the daily job, empty at any other time.
* ``audit_retention_run``: the day the daily job last ran for each club (empty scope: the
  entries of no club).
* The guard of the table: an UPDATE is refused as before; a DELETE is refused unless the
  entry is named in ``audit_removal`` and is older than ``KEPT_DAYS`` days (a little less
  than the shortest term a club may choose: its days are those of its own clock).

Nothing is removed here. The downgrade puts the old guard back and forgets the classes.

Revision ID: core_0018
Revises: core_0017
Create Date: 2026-12-23 12:00:00
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "core_0018"
down_revision: str | Sequence[str] | None = "core_0017"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

KEPT_DAYS = 88

# The rule of ``app.core.audit.kinds`` as it was when this migration was written.
ACTIONS = (
    "purge",
    "redact",
    "retention",
    "export",
    "download",
    "view",
    "print",
    "new_link",
    "mail_shared",
    "mail_share_revoked",
    "login",
    "login_failed",
    "login_locked",
    "login_2fa_pending",
    "logout",
    "password_change",
    "password_reset",
    "password_reset_requested",
    "password_reset_link",
    "password_reset_link_failed",
    "password_reset_by_link",
    "password_reset_by_email",
    "session_revoked",
    "sign_in_renewed",
    "invitation_accepted",
    "club_switch",
    "permission_preset",
    "permission_reset",
    "appointees_released",
    "staff_removed",
    "setup",
    "storage_location",
    "backup",
)
ACTION_PREFIXES = ("2fa_", "cloud_")
TABLES = (
    "user",
    "user_club",
    "invitation",
    "permission_grant",
    "role_grant",
    "module_setting",
    "ui_setting",
    "club_option",
    "club",
    "backup",
    "trash",
    "audit_log",
    "portal_link",
    "member_club",
    "mailbox_share",
    "helper_share",
    "medical_certificate",
    "medical_certificate_upload",
    "insurance_policy",
    "insurance_policy_upload",
    "tournament_request",
    "restriction",
    "membership",
    "membership_freeze",
    "membership_payment",
    "membership_plan",
    "membership_payment_details",
    "membership_discount_rule",
    "membership_discount_group",
    "membership_discount_member",
    "expense",
    "expense_category",
    "shop_order",
    "club_mail",
    "athlete_share",
    "cloud",
)
# An entry of an ordinary table that names one of these columns.
FIELDS = (
    ("athlete", "consent_given"),
    ("athlete", "consent_date"),
    ("athlete", "consent_doc_key"),
    ("trial", "consent_at"),
    ("trial", "price"),
    ("federation_membership", "fee_amount"),
    ("federation_membership", "fee_paid"),
    ("federation_membership", "fee_paid_on"),
    ("tg_chat", "post_user_ids"),
    ("tg_chat", "post_roles"),
    ("tg_club_settings", "unlinked_user_ids"),
    ("equipment_issue", "deposit"),
    ("shop_item", "price"),
)

audit_log = sa.table(
    "audit_log",
    sa.column("action", sa.String),
    sa.column("entity_type", sa.String),
    sa.column("changes", sa.JSON),
    sa.column("important", sa.Boolean),
)


def classify() -> sa.Update:
    """The class of the entries of before. A new record names every column, filled or
    not, so its entry is taken for an important one: kept longer, never shorter."""
    text = sa.cast(audit_log.c.changes, sa.String)
    return (
        audit_log.update()
        .where(
            sa.or_(
                audit_log.c.action.in_(ACTIONS),
                *(audit_log.c.action.startswith(p, autoescape=True) for p in ACTION_PREFIXES),
                audit_log.c.entity_type.in_(TABLES),
                *(
                    (audit_log.c.entity_type == table) & text.contains(f'"{field}"')
                    for table, field in FIELDS
                ),
            )
        )
        .values(important=sa.true())
    )


def _drop_guards(dialect: str) -> None:
    if dialect == "sqlite":
        op.execute("DROP TRIGGER IF EXISTS audit_log_no_update")
        op.execute("DROP TRIGGER IF EXISTS audit_log_no_delete")
    elif dialect == "postgresql":
        op.execute("DROP TRIGGER IF EXISTS audit_log_append_only ON audit_log")


def _create_guards(dialect: str, *, removal: bool) -> None:
    """``removal``: with the way out for an entry whose term is over; else as
    ``core_0001`` created them."""
    if dialect == "sqlite":
        op.execute(
            "CREATE TRIGGER audit_log_no_update BEFORE UPDATE ON audit_log "
            "BEGIN SELECT RAISE(ABORT, 'audit_log is append-only'); END"
        )
        when = (
            f"WHEN NOT (OLD.created_at < datetime('now', '-{KEPT_DAYS} days') AND EXISTS "  # noqa: S608
            "(SELECT 1 FROM audit_removal WHERE entry_id = OLD.id)) "
        )
        op.execute(
            "CREATE TRIGGER audit_log_no_delete BEFORE DELETE ON audit_log "
            f"{when if removal else ''}"
            "BEGIN SELECT RAISE(ABORT, 'audit_log is append-only'); END"
        )
    elif dialect == "postgresql":
        way_out = (
            f"IF TG_OP = 'DELETE' AND OLD.created_at < now() - interval '{KEPT_DAYS} days' "  # noqa: S608
            "AND EXISTS (SELECT 1 FROM audit_removal WHERE entry_id = OLD.id) "
            "THEN RETURN OLD; END IF; "
        )
        op.execute(
            "CREATE OR REPLACE FUNCTION audit_log_append_only() RETURNS trigger AS $$ BEGIN "
            f"{way_out if removal else ''}"
            "RAISE EXCEPTION 'audit_log is append-only'; END; $$ LANGUAGE plpgsql"
        )
        op.execute(
            "CREATE TRIGGER audit_log_append_only BEFORE UPDATE OR DELETE ON audit_log "
            "FOR EACH ROW EXECUTE FUNCTION audit_log_append_only()"
        )


def upgrade() -> None:
    dialect = op.get_bind().dialect.name
    op.create_table(
        "audit_removal",
        sa.Column("entry_id", sa.String(length=26), nullable=False),
        sa.PrimaryKeyConstraint("entry_id", name=op.f("pk_audit_removal")),
    )
    op.create_table(
        "audit_retention_run",
        sa.Column("scope", sa.String(length=26), nullable=False),
        sa.Column("last_day", sa.Date(), nullable=False),
        sa.PrimaryKeyConstraint("scope", name=op.f("pk_audit_retention_run")),
    )
    # Not a batch: rebuilding the table on SQLite would drop its guards.
    op.add_column(
        "audit_log",
        sa.Column("important", sa.Boolean(), nullable=False, server_default=sa.false()),
    )
    _drop_guards(dialect)
    op.execute(classify())
    _create_guards(dialect, removal=True)


def downgrade() -> None:
    dialect = op.get_bind().dialect.name
    _drop_guards(dialect)
    _create_guards(dialect, removal=False)
    op.drop_column("audit_log", "important")
    op.drop_table("audit_retention_run")
    op.drop_table("audit_removal")
