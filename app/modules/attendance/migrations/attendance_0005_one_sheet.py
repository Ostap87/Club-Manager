"""attendance: one live sheet per training of a group

A unique index is the second line behind the lock the service takes: two requests at the
same moment can no longer leave two sheets of one training (each would use up a training
of the memberships).

A database may hold such doubles already. Nothing is deleted or merged here: which marks
are right is for a person to say. Of the live sheets of one training the one that says
most stays the sheet (it has marks or a note; of several, the oldest: the one the
service finds), the others get ``twin`` and are left out of the index. So the index is
always made, the schema is the same in every installation, and every other training is
guarded at once. The program shows the doubled trainings to the administrator
(«Потребує уваги») until one sheet of each is left; then that one is inside the index
again (``settle_twins``).

Revision ID: attendance_0005
Revises: attendance_0004
Create Date: 2026-12-24 12:00:00
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "attendance_0005"
down_revision: str | Sequence[str] | None = "attendance_0004"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

ONE_SHEET = "deleted_at IS NULL AND source IS NOT NULL AND NOT twin"
KEY = ("club_id", "member_club_id", "source", "held_on")
WITH_HOUR = "uq_attendance_session_training"
NO_HOUR = "uq_attendance_session_training_no_hour"


def _mark_twins() -> None:
    session = sa.table(
        "attendance_session",
        sa.column("id", sa.String),
        sa.column("club_id", sa.String),
        sa.column("member_club_id", sa.String),
        sa.column("source", sa.String),
        sa.column("held_on", sa.Date),
        sa.column("start_time", sa.Time),
        sa.column("note", sa.String),
        sa.column("deleted_at", sa.DateTime),
        sa.column("twin", sa.Boolean),
    )
    mark = sa.table("attendance_mark", sa.column("session_id", sa.String))
    says = sa.or_(
        sa.exists().where(mark.c.session_id == session.c.id),
        sa.func.coalesce(session.c.note, "") != "",
    )
    bind = op.get_bind()
    rows = bind.execute(
        sa.select(
            session.c.id,
            session.c.club_id,
            session.c.member_club_id,
            session.c.source,
            session.c.held_on,
            session.c.start_time,
            says.label("says"),
        ).where(session.c.deleted_at.is_(None), session.c.source.is_not(None))
    ).all()
    sheets: dict[tuple[object, ...], list[tuple[bool, str]]] = {}
    for sid, club, member_club, source, day, start, tells in rows:
        sheets.setdefault((club, member_club, source, day, start), []).append((not tells, sid))
    twins = [sid for found in sheets.values() for _empty, sid in sorted(found)[1:]]
    for i in range(0, len(twins), 500):
        bind.execute(
            sa.update(session).where(session.c.id.in_(twins[i : i + 500])).values(twin=True)
        )


def upgrade() -> None:
    op.add_column(
        "attendance_session",
        sa.Column("twin", sa.Boolean(), nullable=False, server_default=sa.false()),
    )
    _mark_twins()
    for name, columns, hour in (
        (WITH_HOUR, [*KEY, "start_time"], "start_time IS NOT NULL"),
        (NO_HOUR, list(KEY), "start_time IS NULL"),
    ):
        where = sa.text(f"{ONE_SHEET} AND {hour}")
        op.create_index(
            name,
            "attendance_session",
            columns,
            unique=True,
            sqlite_where=where,
            postgresql_where=where,
        )


def downgrade() -> None:
    op.drop_index(NO_HOUR, table_name="attendance_session")
    op.drop_index(WITH_HOUR, table_name="attendance_session")
    op.drop_column("attendance_session", "twin")
