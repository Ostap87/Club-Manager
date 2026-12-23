"""equipment: "return of equipment" for those who chose their kinds of notices before it

Revision ID: equipment_0002
Revises: equipment_0001
Create Date: 2026-12-22 23:30:00

A person who saved the settings of the notices (linking Telegram saves them too) hears
exactly the stored kinds, so a kind that did not exist then would never reach them.
Whoever had every kind ticked gets the new one as well and can untick it; whoever left
some out keeps the choice as it is.

The table belongs to the module ``notifications``, which may be missing: hence no
``depends_on``. In a new database it is empty or not there yet, and nothing is to be done.
"""

import json
from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "equipment_0002"
down_revision: str | Sequence[str] | None = "equipment_0001"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

KIND = "equipment_return"
COMMON = {
    "tournament_upcoming",
    "medical_expiring",
    "insurance_expiring",
    "membership_expiring",
    "membership_debt",
    "custom",
}
# "team_departure" came later than the settings and may be missing from a full choice.
EVERYTHING = (
    COMMON | {"birthday", "result_added"},  # the staff
    COMMON | {"club_reply", "announcement", "change_decided"},  # a personal cabinet
)

pref = sa.table("notification_pref", sa.column("id", sa.String), sa.column("kinds", sa.JSON))


def _rows() -> list[tuple[str, list[str]]]:
    bind = op.get_bind()
    if not sa.inspect(bind).has_table(pref.name):
        return []
    found = []
    for id_, kinds in bind.execute(sa.select(pref.c.id, pref.c.kinds)).all():
        if isinstance(kinds, str):  # stored as a text inside the JSON
            kinds = json.loads(kinds)
        if isinstance(kinds, list):
            found.append((id_, kinds))
    return found


def _store(id_: str, kinds: list[str]) -> None:
    op.get_bind().execute(sa.update(pref).where(pref.c.id == id_).values(kinds=kinds))


def upgrade() -> None:
    for id_, kinds in _rows():
        if KIND not in kinds and any(full <= set(kinds) for full in EVERYTHING):
            _store(id_, [*kinds, KIND])


def downgrade() -> None:
    for id_, kinds in _rows():
        if KIND in kinds:
            _store(id_, [k for k in kinds if k != KIND])
