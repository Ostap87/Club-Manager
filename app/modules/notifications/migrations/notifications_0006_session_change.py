"""notifications: the new kind "changes of trainings" for the cabinets that chose kinds

Revision ID: notifications_0006
Revises: notifications_0005
Create Date: 2026-12-22 12:30:00

A cabinet that saved its choice (also by linking Telegram, which stores the defaults)
hears exactly the stored kinds, so a kind that did not exist then would never reach it,
and nobody would learn that a training is cancelled. Whoever hears the club's
announcements gets the new kind too; the person can untick it. Whoever unticked the
announcements is left alone. The staff's rows never hold "announcement".
"""

import json
from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "notifications_0006"
down_revision: str | Sequence[str] | None = "notifications_0005"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

KIND, NEWS = "session_change", "announcement"

pref = sa.table("notification_pref", sa.column("id", sa.String), sa.column("kinds", sa.JSON))


def _rows() -> list[tuple[str, list[str]]]:
    found = []
    for id_, kinds in op.get_bind().execute(sa.select(pref.c.id, pref.c.kinds)):
        if isinstance(kinds, str):  # stored as a text inside the JSON
            kinds = json.loads(kinds)
        if isinstance(kinds, list):
            found.append((id_, kinds))
    return found


def _store(id_: str, kinds: list[str]) -> None:
    op.get_bind().execute(sa.update(pref).where(pref.c.id == id_).values(kinds=kinds))


def upgrade() -> None:
    for id_, kinds in _rows():
        if NEWS in kinds and KIND not in kinds:
            _store(id_, [*kinds, KIND])


def downgrade() -> None:
    for id_, kinds in _rows():
        if KIND in kinds:
            _store(id_, [k for k in kinds if k != KIND])
