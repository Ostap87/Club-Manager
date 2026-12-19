"""groups: a coach or a responsible person for every group

A group without a coach (one that rents the hall and trains on its own) names a
responsible person: one of the club's staff (``responsible_user_id``) or someone from
outside, by name and phone. From now on the forms and the API refuse a group with
neither.

Existing groups without a coach get one, once: whoever created the group (the
``create`` entry of the change log), if that user is still an active coach or
administrator of the group's club. Groups for which that is impossible stay as they are;
the pages mark them, and they cannot be saved until a coach or a responsible person is
set. Nothing is recorded in the change log (as other data migrations, e.g.
membership_0003).

Revision ID: groups_0004
Revises: groups_0003
Create Date: 2026-12-19 12:00:00
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "groups_0004"
down_revision: str | Sequence[str] | None = "groups_0003"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

# Frozen copies: a later change of the models must not change what this migration did.
STAFF_ROLES = ("coach", "admin")
GROUP = sa.table(
    "training_group",
    sa.column("id", sa.String),
    sa.column("club_id", sa.String),
    sa.column("coach_user_id", sa.String),
    sa.column("responsible_user_id", sa.String),
    sa.column("responsible_name", sa.String),
    sa.column("responsible_phone", sa.String),
)
AUDIT = sa.table(
    "audit_log",
    sa.column("id", sa.String),
    sa.column("actor_id", sa.String),
    sa.column("action", sa.String),
    sa.column("entity_type", sa.String),
    sa.column("entity_id", sa.String),
    sa.column("created_at", sa.DateTime(timezone=True)),
)
USER = sa.table(
    "user",
    sa.column("id", sa.String),
    sa.column("is_active", sa.Boolean),
    sa.column("deleted_at", sa.DateTime(timezone=True)),
)
USER_CLUB = sa.table(
    "user_club",
    sa.column("user_id", sa.String),
    sa.column("club_id", sa.String),
    sa.column("role", sa.String),
)


def _creator(bind: sa.Connection, group_id: str) -> str | None:
    """The user of the first ``create`` entry of the group in the change log."""
    return bind.execute(
        sa.select(AUDIT.c.actor_id)
        .where(
            AUDIT.c.entity_type == "training_group",
            AUDIT.c.entity_id == group_id,
            AUDIT.c.action == "create",
            AUDIT.c.actor_id.is_not(None),
        )
        .order_by(AUDIT.c.created_at, AUDIT.c.id)
        .limit(1)
    ).scalar()


def _is_staff(bind: sa.Connection, user_id: str, club_id: str) -> bool:
    """An active coach or administrator of the club: whoever may lead a group."""
    found = bind.execute(
        sa.select(USER.c.id)
        .join(USER_CLUB, USER_CLUB.c.user_id == USER.c.id)
        .where(
            USER.c.id == user_id,
            USER.c.is_active.is_(True),
            USER.c.deleted_at.is_(None),
            USER_CLUB.c.club_id == club_id,
            USER_CLUB.c.role.in_(STAFF_ROLES),
        )
        .limit(1)
    ).first()
    return found is not None


def assign_creators(bind: sa.Connection) -> tuple[int, int]:
    """Give every group with neither a coach nor a responsible person its creator as the
    coach, where the creator is still the club's active staff. Deleted groups too: they
    may be restored. Returns (groups assigned, groups left without anybody); a second
    run assigns nothing new."""
    rows = bind.execute(
        sa.select(GROUP.c.id, GROUP.c.club_id).where(
            GROUP.c.coach_user_id.is_(None),
            GROUP.c.responsible_user_id.is_(None),
            sa.or_(GROUP.c.responsible_name.is_(None), GROUP.c.responsible_phone.is_(None)),
        )
    ).all()
    assigned = 0
    for group_id, club_id in rows:
        creator = _creator(bind, group_id)
        if creator and _is_staff(bind, creator, club_id):
            bind.execute(
                sa.update(GROUP).where(GROUP.c.id == group_id).values(coach_user_id=creator)
            )
            assigned += 1
    return assigned, len(rows) - assigned


def upgrade() -> None:
    with op.batch_alter_table("training_group", schema=None) as batch_op:
        batch_op.add_column(sa.Column("responsible_user_id", sa.String(length=26), nullable=True))
        batch_op.add_column(sa.Column("responsible_name", sa.String(length=120), nullable=True))
        batch_op.add_column(sa.Column("responsible_phone", sa.String(length=32), nullable=True))
        batch_op.create_foreign_key(
            batch_op.f("fk_training_group_responsible_user_id_user"),
            "user",
            ["responsible_user_id"],
            ["id"],
            ondelete="SET NULL",
        )
    assign_creators(op.get_bind())


def downgrade() -> None:
    # The coaches given by the upgrade stay: they are real coaches of the club.
    with op.batch_alter_table("training_group", schema=None) as batch_op:
        batch_op.drop_constraint(
            batch_op.f("fk_training_group_responsible_user_id_user"), type_="foreignkey"
        )
        batch_op.drop_column("responsible_phone")
        batch_op.drop_column("responsible_name")
        batch_op.drop_column("responsible_user_id")
